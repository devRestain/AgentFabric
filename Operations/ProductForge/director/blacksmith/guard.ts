import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { homedir } from "node:os";
import { basename, resolve } from "node:path";

function protectedPath(cwd: string, path: string): boolean {
  const absolute = resolve(cwd, path.replace(/^@/, "").replace(/^~\//, `${homedir()}/`));
  return /\/(?:Vaults\/Specs\/[^/]+\/spec|Operations\/ProductForge\/(?:\.agents\/skills|director))(?:\/|$)/.test(absolute);
}

// A tripwire for obvious literal commands, not a shell parser or a sandbox.
// Expansions, aliases, scripts, symlinks and indirect writes aren't resolved.
function bashReason(command: string, cwd: string): string | undefined {
  const tokens = /&>>?|>\||>>?|[;|&()\n]|(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'"\\;|&()<>])+/g;
  const parts: string[][] = [[]];
  for (const token of command.match(tokens) ?? []) {
    if (/^[;|&()\n]$/.test(token)) parts.push([]);
    else parts.at(-1)!.push(token);
  }
  for (const raw of parts) {
    const words = raw.map((word) => word.replace(/\\(.)|'([^']*)'|"([^"\\]*)"/g,
      (_match, escaped, single, double) => escaped ?? single ?? double));
    const [program = "", ...args] = words;
    const name = basename(program);
    if (name === "git" || name === "gh") {
      while (args[0]?.startsWith("-")) {
        const option = args.shift()!;
        if (["-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "-R", "--repo"].includes(option)) args.shift();
      }
      const subcommand = args.shift();
      if (name === "gh" && subcommand === "pr" && args[0] === "merge") return "blacksmith: only the owner merges PRs";
      if (name === "git" && subcommand === "push" && args.some((arg) => /^(?:--force(?:-with-lease)?(?:=|$)|-[a-zA-Z]*f[a-zA-Z]*$|\+)/.test(arg))) {
        return "blacksmith: force-push is not allowed";
      }
      if (name === "git" && subcommand === "add" && args.some((arg) => /^(?:-[a-zA-Z]*A[a-zA-Z]*|--all|\.\/?)$/.test(arg))) {
        return "blacksmith: stage explicit paths, not all changes";
      }
    }

    const targets = raw.flatMap((token, i) => /^(?:&?>>?|>\|)$/.test(token) ? [words[i + 1] ?? ""] : []);
    if (name === "tee" || name === "rm" || name === "mv" ||
        (name === "sed" && args.some((arg) => /^(?:-[nEr]*i|--in-place(?:=|$))/.test(arg)))) targets.push(...args);
    if (name === "cp") {
      const target = args.findIndex((arg) => /^(?:-t|--target-directory)(?:=|$)/.test(arg));
      targets.push(target < 0 ? args.at(-1) ?? "" : args[target].split("=", 2)[1] ?? args[target + 1] ?? "");
    }
    for (const target of targets) {
      if (target && protectedPath(cwd, target)) return `blacksmith: writes to ${target} are not allowed`;
    }
    if (name === "cd" && args[0]) cwd = resolve(cwd, args[0]);
  }
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", (event, ctx) => {
    let reason: string | undefined;
    if (event.toolName === "bash" && typeof event.input.command === "string") {
      reason = bashReason(event.input.command, ctx.cwd);
    } else if ((event.toolName === "edit" || event.toolName === "write") &&
               typeof event.input.path === "string" && protectedPath(ctx.cwd, event.input.path)) {
      reason = `blacksmith: writes to ${event.input.path} are not allowed`;
    }
    return reason ? { block: true, reason } : undefined;
  });
}
