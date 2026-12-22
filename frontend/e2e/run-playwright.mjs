import { spawn } from "node:child_process";
import { resolve } from "node:path";

const cliPath = resolve("node_modules/@playwright/test/cli.js");
const child = spawn(process.execPath, [cliPath, "test", ...process.argv.slice(2)], {
  cwd: process.cwd(),
  env: process.env,
  stdio: ["ignore", "pipe", "pipe"],
  windowsHide: true,
});

child.stdout.pipe(process.stdout);
child.stderr.pipe(process.stderr);

child.once("error", (error) => {
  process.stderr.write(`Playwright process could not start (${error.code ?? error.name}).\n`);
  process.exitCode = 1;
});

child.once("exit", (code, signal) => {
  process.exitCode = signal ? 1 : (code ?? 1);
});
