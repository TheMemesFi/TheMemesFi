import {loadRuntimeConfig} from "./runtime-config.ts";
import {createProductionRuntimeTasks} from "./runtime-tasks.ts";
import {redactRuntimeError} from "./service.ts";

const log = (message: string): void => {
  process.stdout.write(`${message}\n`);
};

async function main(): Promise<void> {
  const config = await loadRuntimeConfig();
  if (config.mode !== "dry-run") throw new Error("the one-shot audit command is dry-run only");
  const tasks = await createProductionRuntimeTasks(config, null, log);
  const controller = new AbortController();
  await tasks.scanFinalizedBlocks(controller.signal);
  await tasks.runRewardCycle(controller.signal);
}

await main().catch((error: unknown) => {
  process.stderr.write(`${redactRuntimeError(error)}\n`);
  process.exitCode = 1;
});
