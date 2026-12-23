const { execFileSync, execSync } = require("child_process");
const esbuild = require("esbuild");
const fs = require("fs");
const os = require("os");
const path = require("path");

const root = __dirname;

function run(command) {
  return execSync(command, { encoding: "utf8", cwd: root });
}

function runTool(entry, args) {
  execFileSync(process.execPath, [path.join(root, entry), ...args], {
    cwd: root,
    stdio: "inherit",
  });
}

function normalize(filePath) {
  return fs.readFileSync(filePath, "utf8").replace(/\r\n/g, "\n");
}

function fail(message) {
  const error = new Error(message);
  error.status = 1;
  throw error;
}

function requireGenerated(fileName) {
  const filePath = path.join(root, fileName);
  if (!fs.existsSync(filePath)) {
    fail(`BotLab is missing generated asset ${fileName}.`);
  }
  return filePath;
}

function assertMatchesSource(fileName, rebuiltPath) {
  const generatedPath = requireGenerated(fileName);
  if (normalize(generatedPath) !== normalize(rebuiltPath)) {
    fail(
      `BotLab generated asset ${fileName} does not match its current source files.`
    );
  }
}

const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "botlab-check-"));

try {
  run("git ls-files --error-unmatch landing.js tailwind.css");
  requireGenerated("landing.js");
  requireGenerated("tailwind.css");

  const rebuiltJs = path.join(tempDir, "landing.js");
  const rebuiltCss = path.join(tempDir, "tailwind.css");
  esbuild.buildSync({
    absWorkingDir: root,
    entryPoints: ["landing.jsx"],
    outfile: rebuiltJs,
    jsx: "transform",
    jsxFactory: "React.createElement",
    jsxFragment: "React.Fragment",
    minify: true,
    logLevel: "info",
  });
  runTool(path.join("node_modules", "tailwindcss", "lib", "cli.js"), [
    "-c",
    "tailwind.config.js",
    "-i",
    "tailwind.input.css",
    "-o",
    rebuiltCss,
    "--minify",
  ]);
  assertMatchesSource("landing.js", rebuiltJs);
  assertMatchesSource("tailwind.css", rebuiltCss);

  run("git diff --exit-code -- .");
  const untracked = run("git ls-files --others --exclude-standard -- .").trim();
  if (untracked) {
    fail(
      "BotLab has untracked files that are not part of the commit:\n" + untracked
    );
  }
} catch (error) {
  if (error.stdout) process.stdout.write(error.stdout);
  if (error.stderr) process.stderr.write(error.stderr);
  if (error.message && !error.stdout && !error.stderr) {
    console.error(error.message);
  }
  process.exitCode = error.status || 1;
} finally {
  fs.rmSync(tempDir, { recursive: true, force: true });
}
