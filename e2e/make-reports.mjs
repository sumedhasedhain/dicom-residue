// Runs the real command line tool on the synthetic exports; the tests open its reports.
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";

export const OUT = fileURLToPath(new URL("./test-results/reports", import.meta.url));
const root = fileURLToPath(new URL("..", import.meta.url));
const venv = [".venv/Scripts/python.exe", ".venv/bin/python"].map((p) => root + p);
const python = venv.find(existsSync) ?? "python";

function run(expected, ...args) {
  const done = spawnSync(python, ["-m", ...args], { encoding: "utf-8" });
  if (done.status !== expected) throw new Error(`exit ${done.status}: ${done.stderr}`);
}

export default function setup() {
  rmSync(OUT, { recursive: true, force: true });
  mkdirSync(OUT, { recursive: true });
  run(0, "dicom_residue.demo", "leaky", `${OUT}/leaky`);
  run(0, "dicom_residue.demo", "clean", `${OUT}/clean`);
  const known = ["--known", `${OUT}/leaky-known.csv`];
  run(1, "dicom_residue", `${OUT}/leaky`, ...known, "--html", `${OUT}/leaky.html`);
  run(1, "dicom_residue", `${OUT}/leaky`, ...known, "--reveal", "--html", `${OUT}/reveal.html`);
  run(0, "dicom_residue", `${OUT}/clean`, "--html", `${OUT}/clean.html`);
}
