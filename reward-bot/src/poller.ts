import type {HolderIndexer} from "./holder-indexer.ts";
import type {SyncResult} from "./types.ts";

export const DEFAULT_HOLDER_POLL_INTERVAL_MS = 3_000;

export interface PollerOptions {
  readonly intervalMs?: number;
  readonly maxRetries?: number;
  readonly initialBackoffMs?: number;
  readonly maximumBackoffMs?: number;
  readonly isRetryable?: (error: unknown) => boolean;
}

export interface PollErrorContext {
  readonly attempt: number;
  readonly willRetry: boolean;
}

function defaultRetryable(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /(?:429|rate limit|too many requests|timeout|timed out|temporar|network|fetch failed|econnreset|econnrefused)/i.test(message);
}

function requireSafeInteger(value: number, label: string, minimum: number, maximum: number): void {
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    throw new Error(`${label} must be an integer between ${minimum} and ${maximum}`);
  }
}

function abortableDelay(milliseconds: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(done, milliseconds);
    function done(): void {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done, {once: true});
  });
}

export class NonOverlappingPoller {
  readonly #intervalMs: number;
  readonly #maxRetries: number;
  readonly #initialBackoffMs: number;
  readonly #maximumBackoffMs: number;
  readonly #isRetryable: (error: unknown) => boolean;
  #running = false;

  constructor(input: number | PollerOptions = {}) {
    const options = typeof input === "number" ? {intervalMs: input} : input;
    const intervalMs = options.intervalMs ?? DEFAULT_HOLDER_POLL_INTERVAL_MS;
    const maxRetries = options.maxRetries ?? 3;
    const initialBackoffMs = options.initialBackoffMs ?? 250;
    const maximumBackoffMs = options.maximumBackoffMs ?? DEFAULT_HOLDER_POLL_INTERVAL_MS;
    requireSafeInteger(intervalMs, "poll interval", 1, 3_600_000);
    requireSafeInteger(maxRetries, "maxRetries", 0, 10);
    requireSafeInteger(initialBackoffMs, "initialBackoffMs", 1, 60_000);
    requireSafeInteger(maximumBackoffMs, "maximumBackoffMs", initialBackoffMs, 300_000);
    this.#intervalMs = intervalMs;
    this.#maxRetries = maxRetries;
    this.#initialBackoffMs = initialBackoffMs;
    this.#maximumBackoffMs = maximumBackoffMs;
    this.#isRetryable = options.isRetryable ?? defaultRetryable;
  }

  async run(
    task: () => Promise<void>,
    signal: AbortSignal,
    onError: (error: unknown, context: PollErrorContext) => void | Promise<void> = () => undefined,
  ): Promise<void> {
    if (this.#running) throw new Error("poller is already running");
    this.#running = true;
    try {
      while (!signal.aborted) {
        let attempt = 0;
        while (!signal.aborted) {
          try {
            await task();
            break;
          } catch (error) {
            attempt += 1;
            const willRetry = attempt <= this.#maxRetries && this.#isRetryable(error) && !signal.aborted;
            await onError(error, {attempt, willRetry});
            if (!willRetry) break;
            const backoff = Math.min(this.#initialBackoffMs * 2 ** (attempt - 1), this.#maximumBackoffMs);
            await abortableDelay(backoff, signal);
          }
        }
        if (!signal.aborted) await abortableDelay(this.#intervalMs, signal);
      }
    } finally {
      this.#running = false;
    }
  }
}

export class HolderScanLoop {
  readonly #indexer: HolderIndexer;
  readonly #poller: NonOverlappingPoller;

  constructor(indexer: HolderIndexer, options: number | PollerOptions = {}) {
    this.#indexer = indexer;
    this.#poller = new NonOverlappingPoller(options);
  }

  run(
    signal: AbortSignal,
    onResult: (result: SyncResult) => void | Promise<void> = () => undefined,
    onError: (error: unknown, context: PollErrorContext) => void | Promise<void> = () => undefined,
  ): Promise<void> {
    return this.#poller.run(async () => {
      const result = await this.#indexer.syncOnce();
      await onResult(result);
    }, signal, onError);
  }
}
