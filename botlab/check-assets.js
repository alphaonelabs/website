const { execSync } = require("child_process");

function run(command) {
  return execSync(command, { encoding: "utf8" });
}

try {
  run("git ls-files --error-unmatch landing.js tailwind.css");
  run("git diff --exit-code -- .");
  const untracked = run("git ls-files --others --exclude-standard -- .").trim();
  if (untracked) {
    console.error("BotLab has untracked files that are not part of the commit:");
    console.error(untracked);
    process.exit(1);
  }
} catch (error) {
  if (error.stdout) process.stdout.write(error.stdout);
  if (error.stderr) process.stderr.write(error.stderr);
  process.exit(error.status || 1);
}
