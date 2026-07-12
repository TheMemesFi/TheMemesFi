import {
  CYCLE_INTERVAL_MS,
  HOLDER_POLL_INTERVAL_MS,
} from "./runtime-config.ts";
import {ROBINHOOD_MAINNET_CHAIN_ID} from "./route-config.ts";
import type {Address, Hex32} from "./types.ts";

export interface RewardBotRuntimeTasks {
  /** Incrementally scans only new finalized mETF blocks. */
  scanFinalizedBlocks(signal: AbortSignal): Promise<void>;
  /** Runs one restart-safe funding/buy/snapshot/payout cycle, or returns without work. */
  runRewardCycle(signal: AbortSignal): Promise<void>;
}

export interface RuntimeClock {
  now(): number;
  delay(milliseconds: number, signal: AbortSignal): Promise<void>;
}

export interface CriticalRpcState {
  readonly chainId: number;
  readonly finalizedBlockNumber: bigint;
  readonly finalizedBlockHash: Hex32;
  readonly operatorBalances: readonly {readonly token: Address; readonly balance: bigint}[];
  readonly codeHashes: readonly {readonly target: Address; readonly codeHash: Hex32}[];
  readonly poolStateHashes: readonly {readonly pool: string; readonly stateHash: Hex32}[];
}

export interface CriticalRpcReader {
  readCriticalState(signal: AbortSignal): Promise<CriticalRpcState>;
}

export class RpcConsensusMismatchError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RpcConsensusMismatchError";
  }
}

export class RetryableRuntimeError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "RetryableRuntimeError";
  }
}

function comparableCriticalState(state: CriticalRpcState): string {
  const balances = [...state.operatorBalances]
    .map((entry) => [entry.token.toLowerCase(), entry.balance.toString()] as const)
    .sort(([left], [right]) => left.localeCompare(right));
  const codeHashes = [...state.codeHashes]
    .map((entry) => [entry.target.toLowerCase(), entry.codeHash.toLowerCase()] as const)
    .sort(([left], [right]) => left.localeCompare(right));
  const poolStates = [...state.poolStateHashes]
    .map((entry) => [entry.pool.toLowerCase(), entry.stateHash.toLowerCase()] as const)
    .sort(([left], [right]) => left.localeCompare(right));
  return JSON.stringify({
    chainId: state.chainId,
    finalizedBlockNumber: state.finalizedBlockNumber.toString(),
    finalizedBlockHash: state.finalizedBlockHash.toLowerCase(),
    balances,
    codeHashes,
    poolStates,
  });
}

/** Exact two-provider agreement is required before a critical live read is consumed. */
export async function requireDualRpcConsensus(
  primary: CriticalRpcReader,
  secondary: CriticalRpcReader,
  signal: AbortSignal,
): Promise<CriticalRpcState> {
  const [primaryState, secondaryState] = await Promise.all([
    primary.readCriticalState(signal),
    secondary.readCriticalState(signal),
  ]);
  if (primaryState.chainId !== ROBINHOOD_MAINNET_CHAIN_ID
    || secondaryState.chainId !== ROBINHOOD_MAINNET_CHAIN_ID) {
    throw new RpcConsensusMismatchError("critical RPC chain identity mismatch");
  }
  if (comparableCriticalState(primaryState) !== comparableCriticalState(secondaryState)) {
    throw new RpcConsensusMismatchError("critical RPC providers disagree or one provider is lagging");
  }
  return primaryState;
}

interface TaskHealth {
  attempts: number;
  successes: number;
  failedRuns: number;
  retries: number;
  lastAttemptAt: number | null;
  lastSuccessAt: number | null;
  lastFailureAt: number | null;
  lastError: string | null;
}

export interface RewardBotHealth {
  readonly status: "stopped" | "starting" | "healthy" | "degraded" | "stopping";
  readonly startedAt: number | null;
  readonly stoppedAt: number | null;
  readonly activeTask: "holder-scan" | "reward-cycle" | null;
  readonly holderScanRunning: boolean;
  readonly rewardCycleRunning: boolean;
  readonly holderScan: Readonly<TaskHealth>;
  readonly rewardCycle: Readonly<TaskHealth>;
}

export interface RewardBotServiceOptions {
  readonly holderPollIntervalMs?: number;
  readonly cycleIntervalMs?: number;
  readonly maximumAttemptsPerRun?: number;
  readonly initialRetryDelayMs?: number;
  readonly maximumRetryDelayMs?: number;
  readonly clock?: RuntimeClock;
  readonly onEvent?: (event: RuntimeServiceEvent) => void;
}

export interface RuntimeServiceEvent {
  readonly task: "holder-scan" | "reward-cycle";
  readonly status: "retrying" | "failed" | "recovered";
  readonly attempt: number;
  readonly message: string;
}

function abortableDelay(milliseconds: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted || milliseconds <= 0) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(finish, milliseconds);
    function finish(): void {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    }
    signal.addEventListener("abort", finish, {once: true});
  });
}

const DEFAULT_CLOCK: RuntimeClock = Object.freeze({
  now: () => Date.now(),
  delay: abortableDelay,
});

function positiveInteger(value: number, label: string, maximum: number): number {
  if (!Number.isSafeInteger(value) || value < 1 || value > maximum) {
    throw new Error(`${label} must be an integer between 1 and ${maximum}`);
  }
  return value;
}

export function redactRuntimeError(error: unknown): string {
  const message = error instanceof Error ? error.message : "unknown runtime failure";
  return message
    .replace(/https?:\/\/[^\s)\]}>,;]+/gi, "[REDACTED_RPC_URL]")
    .replace(/0x[0-9a-fA-F]{64}/g, "[REDACTED_SIGNER_SECRET]")
    .replace(/\b(?:[a-z]+\s+){11,23}[a-z]+\b/gi, "[REDACTED_SECRET_PHRASE]")
    .slice(0, 1_000);
}

function isRetryableRuntimeError(error: unknown): boolean {
  if (error instanceof RetryableRuntimeError) return true;
  if (!(error instanceof Error)) return false;
  return /(?:http\s*429|rate.?limit|timed?\s*out|timeout|econnreset|econnrefused|enotfound|network error|fetch failed)/i
    .test(error.message);
}

function emptyTaskHealth(): TaskHealth {
  return {
    attempts: 0,
    successes: 0,
    failedRuns: 0,
    retries: 0,
    lastAttemptAt: null,
    lastSuccessAt: null,
    lastFailureAt: null,
    lastError: null,
  };
}

/**
 * Owns scheduling only. The actual holder indexer and restart-safe cycle runner are
 * injected, which keeps tests and dry-runs incapable of broadcasting by construction.
 */
export class RewardBotService {
  readonly #tasks: RewardBotRuntimeTasks;
  readonly #holderPollIntervalMs: number;
  readonly #cycleIntervalMs: number;
  readonly #maximumAttemptsPerRun: number;
  readonly #initialRetryDelayMs: number;
  readonly #maximumRetryDelayMs: number;
  readonly #clock: RuntimeClock;
  readonly #onEvent: (event: RuntimeServiceEvent) => void;
  readonly #holderScan = emptyTaskHealth();
  readonly #rewardCycle = emptyTaskHealth();
  #controller: AbortController | null = null;
  #runPromise: Promise<void> | null = null;
  #status: RewardBotHealth["status"] = "stopped";
  #startedAt: number | null = null;
  #stoppedAt: number | null = null;
  #holderScanRunning = false;
  #rewardCycleRunning = false;

  constructor(tasks: RewardBotRuntimeTasks, options: RewardBotServiceOptions = {}) {
    this.#tasks = tasks;
    this.#holderPollIntervalMs = positiveInteger(
      options.holderPollIntervalMs ?? HOLDER_POLL_INTERVAL_MS,
      "holderPollIntervalMs",
      60_000,
    );
    this.#cycleIntervalMs = positiveInteger(
      options.cycleIntervalMs ?? CYCLE_INTERVAL_MS,
      "cycleIntervalMs",
      86_400_000,
    );
    this.#maximumAttemptsPerRun = positiveInteger(
      options.maximumAttemptsPerRun ?? 3,
      "maximumAttemptsPerRun",
      5,
    );
    this.#initialRetryDelayMs = positiveInteger(
      options.initialRetryDelayMs ?? 250,
      "initialRetryDelayMs",
      30_000,
    );
    this.#maximumRetryDelayMs = positiveInteger(
      options.maximumRetryDelayMs ?? 5_000,
      "maximumRetryDelayMs",
      60_000,
    );
    if (this.#maximumRetryDelayMs < this.#initialRetryDelayMs) {
      throw new Error("maximumRetryDelayMs cannot be smaller than initialRetryDelayMs");
    }
    this.#clock = options.clock ?? DEFAULT_CLOCK;
    this.#onEvent = options.onEvent ?? (() => undefined);
  }

  get health(): RewardBotHealth {
    const activeTask = this.#rewardCycleRunning ? "reward-cycle" : this.#holderScanRunning ? "holder-scan" : null;
    return Object.freeze({
      status: this.#status,
      startedAt: this.#startedAt,
      stoppedAt: this.#stoppedAt,
      activeTask,
      holderScanRunning: this.#holderScanRunning,
      rewardCycleRunning: this.#rewardCycleRunning,
      holderScan: Object.freeze({...this.#holderScan}),
      rewardCycle: Object.freeze({...this.#rewardCycle}),
    });
  }

  run(externalSignal?: AbortSignal): Promise<void> {
    if (this.#runPromise !== null) throw new Error("reward bot service is already running");
    const controller = new AbortController();
    this.#controller = controller;
    this.#status = "starting";
    this.#startedAt = this.#clock.now();
    this.#stoppedAt = null;

    const abortFromExternal = (): void => controller.abort(externalSignal?.reason);
    if (externalSignal?.aborted === true) abortFromExternal();
    else externalSignal?.addEventListener("abort", abortFromExternal, {once: true});

    const execution = Promise.all([
      this.#runLoop("holder-scan", 0, this.#holderPollIntervalMs, controller.signal),
      this.#runLoop("reward-cycle", this.#cycleIntervalMs, this.#cycleIntervalMs, controller.signal),
    ]).then(() => undefined).finally(() => {
      externalSignal?.removeEventListener("abort", abortFromExternal);
      this.#holderScanRunning = false;
      this.#rewardCycleRunning = false;
      this.#status = "stopped";
      this.#stoppedAt = this.#clock.now();
      this.#controller = null;
      this.#runPromise = null;
    });
    this.#runPromise = execution;
    return execution;
  }

  async stop(): Promise<void> {
    const running = this.#runPromise;
    if (running === null) return;
    this.#status = "stopping";
    this.#controller?.abort(new Error("reward bot service shutdown requested"));
    await running;
  }

  async #runLoop(
    kind: "holder-scan" | "reward-cycle",
    initialDelayMs: number,
    intervalMs: number,
    signal: AbortSignal,
  ): Promise<void> {
    if (initialDelayMs > 0) await this.#clock.delay(initialDelayMs, signal);
    while (!signal.aborted) {
      if (kind === "holder-scan") this.#holderScanRunning = true;
      else this.#rewardCycleRunning = true;
      try {
        await this.#runWithBoundedRetry(kind, signal);
      } finally {
        if (kind === "holder-scan") this.#holderScanRunning = false;
        else this.#rewardCycleRunning = false;
      }
      if (!signal.aborted) await this.#clock.delay(intervalMs, signal);
    }
  }

  async #runWithBoundedRetry(kind: "holder-scan" | "reward-cycle", signal: AbortSignal): Promise<void> {
    const health = kind === "holder-scan" ? this.#holderScan : this.#rewardCycle;
    const task = kind === "holder-scan"
      ? this.#tasks.scanFinalizedBlocks.bind(this.#tasks)
      : this.#tasks.runRewardCycle.bind(this.#tasks);

    for (let attempt = 1; attempt <= this.#maximumAttemptsPerRun && !signal.aborted; attempt += 1) {
      health.attempts += 1;
      health.lastAttemptAt = this.#clock.now();
      try {
        await task(signal);
        if (signal.aborted) return;
        if (health.lastError !== null) {
          this.#onEvent(Object.freeze({
            task: kind,
            status: "recovered",
            attempt,
            message: "task completed after a previous failure",
          }));
        }
        health.successes += 1;
        health.lastSuccessAt = this.#clock.now();
        health.lastError = null;
        this.#refreshStatus();
        return;
      } catch (error) {
        if (signal.aborted) return;
        health.lastFailureAt = this.#clock.now();
        health.lastError = redactRuntimeError(error);
        this.#status = "degraded";
        const retryable = isRetryableRuntimeError(error);
        if (!retryable || attempt === this.#maximumAttemptsPerRun) {
          health.failedRuns += 1;
          this.#onEvent(Object.freeze({
            task: kind,
            status: "failed",
            attempt,
            message: health.lastError,
          }));
          return;
        }
        health.retries += 1;
        this.#onEvent(Object.freeze({
          task: kind,
          status: "retrying",
          attempt,
          message: health.lastError,
        }));
        const delay = Math.min(
          this.#maximumRetryDelayMs,
          this.#initialRetryDelayMs * (2 ** (attempt - 1)),
        );
        await this.#clock.delay(delay, signal);
      }
    }
  }

  #refreshStatus(): void {
    if (this.#status === "stopping" || this.#status === "stopped") return;
    if (this.#holderScan.lastError !== null || this.#rewardCycle.lastError !== null) {
      this.#status = "degraded";
      return;
    }
    this.#status = this.#holderScan.successes > 0 ? "healthy" : "starting";
  }
}
