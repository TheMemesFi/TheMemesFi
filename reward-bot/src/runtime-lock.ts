import {randomUUID} from "node:crypto";
import {chmod, mkdir, open, readFile, rename, unlink} from "node:fs/promises";
import {join} from "node:path";

export interface RuntimeLock {
  readonly path: string;
  release(): Promise<void>;
}

function processIsAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code !== "ESRCH";
  }
}

export async function acquireRuntimeLock(stateDirectory: string): Promise<RuntimeLock> {
  if (stateDirectory.trim() === "") throw new Error("runtime state directory cannot be empty");
  await mkdir(stateDirectory, {recursive: true, mode: 0o700});
  await chmod(stateDirectory, 0o700);
  const path = join(stateDirectory, ".runtime.lock");
  const token = randomUUID();
  const body = `${JSON.stringify({pid: process.pid, token, startedAt: new Date().toISOString()})}\n`;

  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const handle = await open(path, "wx", 0o600);
      try {
        await handle.writeFile(body, "utf8");
        await handle.sync();
      } finally {
        await handle.close();
      }
      return Object.freeze({
        path,
        async release(): Promise<void> {
          let current: string;
          try {
            current = await readFile(path, "utf8");
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
            throw error;
          }
          if (current !== body) throw new Error("runtime lock ownership changed; refusing to remove it");
          await unlink(path);
        },
      });
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      let existing: {pid?: unknown; token?: unknown};
      try {
        existing = JSON.parse(await readFile(path, "utf8")) as {pid?: unknown; token?: unknown};
      } catch {
        throw new Error("runtime lock exists but is malformed; manual incident review is required");
      }
      if (typeof existing.pid !== "number" || !Number.isSafeInteger(existing.pid) || existing.pid <= 0
        || typeof existing.token !== "string") {
        throw new Error("runtime lock identity is invalid; manual incident review is required");
      }
      if (processIsAlive(existing.pid)) throw new Error(`reward bot is already running as pid ${existing.pid}`);
      const stalePath = join(stateDirectory, `.runtime.lock.stale-${Date.now()}-${existing.token}`);
      try {
        await rename(path, stalePath);
      } catch (renameError) {
        if ((renameError as NodeJS.ErrnoException).code !== "ENOENT") throw renameError;
      }
    }
  }
  throw new Error("could not acquire the reward-bot runtime lock");
}
