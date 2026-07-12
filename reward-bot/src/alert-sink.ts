import type {RuntimeServiceEvent} from "./service.ts";

const ALERT_TIMEOUT_MS = 5_000;
const MAX_PENDING_ALERTS = 32;

interface RuntimeAlertEvent {
  readonly task: RuntimeServiceEvent["task"] | "runtime";
  readonly status: RuntimeServiceEvent["status"] | "starting";
  readonly attempt: number;
  readonly message: string;
}

export class RuntimeAlertSink {
  readonly #url: string;
  readonly #chainId: number;
  readonly #log: (message: string) => void;
  readonly #onFailure: () => void;
  readonly #pending = new Set<Promise<void>>();
  #failed = false;

  constructor(
    url: string,
    chainId: number,
    log: (message: string) => void = () => undefined,
    onFailure: () => void = () => undefined,
  ) {
    this.#url = url;
    this.#chainId = chainId;
    this.#log = log;
    this.#onFailure = onFailure;
  }

  emit(event: RuntimeServiceEvent): void {
    void this.#enqueue(event);
  }

  emitRuntimeFailure(message: string): void {
    void this.#enqueue({task: "runtime", status: "failed", attempt: 1, message});
  }

  async probe(): Promise<void> {
    await this.#enqueue({
      task: "runtime",
      status: "starting",
      attempt: 0,
      message: "runtime alert channel startup probe",
    });
  }

  #enqueue(event: RuntimeAlertEvent): Promise<void> {
    if (this.#pending.size >= MAX_PENDING_ALERTS) {
      this.#fail("runtime alert delivery queue is full; live operations stopped");
      return Promise.resolve();
    }
    const delivery = fetch(this.#url, {
      method: "POST",
      redirect: "error",
      headers: {"content-type": "application/json"},
      body: JSON.stringify({
        schema: "thememes.runtime-alert.v1",
        chainId: this.#chainId,
        emittedAt: new Date().toISOString(),
        task: event.task,
        status: event.status,
        attempt: event.attempt,
        message: event.message,
      }),
      signal: AbortSignal.timeout(ALERT_TIMEOUT_MS),
    }).then((response) => {
      if (!response.ok) throw new Error(`alert endpoint returned HTTP ${response.status}`);
    }).catch(() => {
      this.#fail("runtime alert delivery failed; live operations stopped");
    }).finally(() => {
      this.#pending.delete(delivery);
    });
    this.#pending.add(delivery);
    return delivery;
  }

  async close(): Promise<void> {
    await Promise.allSettled([...this.#pending]);
  }

  #fail(message: string): void {
    if (this.#failed) return;
    this.#failed = true;
    this.#log(message);
    this.#onFailure();
  }
}
