import {runRewardBotCli} from "./cli.ts";
import {loadRuntimeConfig} from "./runtime-config.ts";
import {acquireRuntimeLock} from "./runtime-lock.ts";
import {createProductionRuntimeTasks} from "./runtime-tasks.ts";
import {redactRuntimeError} from "./service.ts";

const log = (message: string): void => {
  process.stdout.write(`${message}\n`);
};

async function main(): Promise<void> {
  const startupConfig = await loadRuntimeConfig();
  const lock = await acquireRuntimeLock(startupConfig.stateDirectory);
  try {
    await runRewardBotCli({
      createRuntimeTasks: (config, signer) => createProductionRuntimeTasks(config, signer, log),
      log,
    });
  } finally {
    await lock.release();
  }
}

await main().catch((error: unknown) => {
  process.stderr.write(`${redactRuntimeError(error)}\n`);
  process.exitCode = 1;
});
