import { existsSync } from "node:fs";
import { spawn } from "node:child_process";

// Prefer the project virtualenv so `npm start` works even when the global
// Python does not have the backend dependencies installed.
const candidates =
  process.platform === "win32"
    ? [".venv/Scripts/python.exe", "backend/.venv/Scripts/python.exe", "python"]
    : [".venv/bin/python", "backend/.venv/bin/python", "python3", "python"];

const python = candidates.find(
  (candidate) => !candidate.includes("/") && !candidate.includes("\\") || existsSync(candidate)
);

if (!python) {
  console.error("Python interpreter not found. Create .venv and install backend/requirements.txt.");
  process.exit(1);
}

const child = spawn(
  python,
  [
    "-m",
    "uvicorn",
    "app.main:app",
    "--reload",
    "--host",
    "0.0.0.0",
    "--port",
    "8000",
    "--app-dir",
    "backend",
  ],
  {
    stdio: "inherit",
    env: { ...process.env, PYTHONUTF8: "1" },
  }
);

child.on("exit", (code) => process.exit(code ?? 1));
