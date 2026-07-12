import {loadGuardedLocalSigner, type GuardedLocalSigner} from "./local-signer.ts";
import {RuntimeAlertSink} from "./alert-sink.ts";
import {loadRuntimeConfig, type RuntimeConfig} from "./runtime-config.ts";
import {redactRuntimeError, RewardBotService, type RewardBotRuntimeTasks} from "./service.ts";

export interface RewardBotCliDependencies {
  /** Wires the separately tested indexer and restart-safe cycle runner. */
  createRuntimeTasks(config: RuntimeConfig, signer: GuardedLocalSigner | null): Promise<RewardBotRuntimeTasks>;
  readonly log?: (message: string) => void;
}

/**
 * Process boundary only. It deliberately has no default runner and therefore cannot
 * broadcast unless an explicit production composition injects one.
 */
export async function runRewardBotCli(
  dependencies: RewardBotCliDependencies,
  environment: Readonly<Record<string, string | undefined>> = process.env,
  externalSignal?: AbortSignal,
): Promise<void> {
  const config = await loadRuntimeConfig(environment);
  const controller = new AbortController();
  const stop = (): void => controller.abort(new Error("process shutdown requested"));
  const stopFromExternal = (): void => controller.abort(externalSignal?.reason);
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);
  if (externalSignal?.aborted === true) stopFromExternal();
  else externalSignal?.addEventListener("abort", stopFromExternal, {once: true});
  const alertSink = config.alertWebhookUrl === null
    ? null
    : new RuntimeAlertSink(
      config.alertWebhookUrl,
      config.chainId,
      dependencies.log,
      () => controller.abort(new Error("runtime alert channel failed")),
    );
  try {
    await alertSink?.probe();
    if (controller.signal.aborted) return;

    let signer: GuardedLocalSigner | null = null;
    if (config.mode === "live") {
      if (config.signerKeyFile === null || config.operator === null) {
        throw new Error("live runtime configuration is missing its guarded signer identity");
      }
      signer = await loadGuardedLocalSigner({
        signerKeyFile: config.signerKeyFile,
        expectedOperator: config.operator,
        repositoryRoot: config.repositoryRoot,
      });
    }

    const tasks = await dependencies.createRuntimeTasks(config, signer);
    const service = new RewardBotService(tasks, {
      holderPollIntervalMs: config.pollIntervalMs,
      cycleIntervalMs: config.cycleIntervalMs,
      onEvent: (event) => {
        dependencies.log?.(
          `runtime ${event.task} ${event.status} attempt=${event.attempt}: ${event.message}`,
        );
        alertSink?.emit(event);
      },
    });
    dependencies.log?.(`reward bot starting in ${config.mode} mode on chain ${config.chainId}`);
    await service.run(controller.signal);
  } catch (error) {
    alertSink?.emitRuntimeFailure(redactRuntimeError(error));
    throw error;
  } finally {
    process.removeListener("SIGINT", stop);
    process.removeListener("SIGTERM", stop);
    externalSignal?.removeEventListener("abort", stopFromExternal);
    await alertSink?.close();
    dependencies.log?.("reward bot stopped");
  }
}
