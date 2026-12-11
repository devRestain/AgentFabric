import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { homedir } from "node:os";
import { basename, normalize, resolve } from "node:path";

const variablePrefix = /^\$(?:[a-zA-Z_]\w*|\{[a-zA-Z_]\w*\})(?:\/|$)/;
const protectedPath = /\/(?:Vaults\/Specs\/(?:[^/]+\/)+spec|Operations\/ProductForge\/(?:\.agents\/skills|director))(?:\/|$)/;

function absolutePath(cwd: string, path: string): string {
  return resolve(cwd, path.replace(/^@/, "").replace(/^~\//, `${homedir()}/`));
}

function bashPath(cwd: string, path: string): string {
  if (variablePrefix.test(path)) return normalize(path);
  if (variablePrefix.test(cwd) && !/^(?:~?\/)/.test(path)) return normalize(`${cwd}/${path}`);
  return absolutePath(cwd, path);
}

function protectedWrite(cwd: string, path: string): string | undefined {
  if (!path) return;
  const target = bashPath(cwd, path);
  if (protectedPath.test(target) || (variablePrefix.test(target) && /\/spec(?:\/|$)/.test(target))) {
    return `blacksmith: writes to ${path} are not allowed`;
  }
}

function options(args: string[]): string[] {
  const end = args.indexOf("--");
  return end < 0 ? args : args.slice(0, end);
}

function shortFlag(args: string[], flag: string): boolean {
  return options(args).some((arg) => /^-[a-zA-Z]+$/.test(arg) && arg.includes(flag));
}

function destination(args: string[]): string {
  const i = options(args).findIndex((arg) => /^(?:-t|--target-directory)(?:=|$)/.test(arg));
  return (i < 0 ? args.at(-1) : args[i].split("=", 2)[1] ?? args[i + 1]) ?? "";
}

// A tripwire for obvious commands, not a shell parser or a sandbox.
// Expansions, aliases, scripts, symlinks and indirect writes aren't resolved.
function bashDecision(command: string, cwd: string): { reason: string } | "confirm" | undefined {
  const tokens = /&>>?|\d*(?:>&|>\||>>?)|[;|&()\n]|(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'"\\;|&()<>])+/g;
  const parts: string[][] = [[]];
  for (const token of command.replace(/\\\r?\n/g, " ").match(tokens) ?? []) {
    if (/^[;|&()\n]$/.test(token)) parts.push([]);
    else parts.at(-1)!.push(token);
  }

  let confirm = false;
  for (const raw of parts) {
    const targets: string[] = [];
    const words: string[] = [];
    const unquote = (word: string) => word.replace(/\\(.)|'([^']*)'|"([^"\\]*)"/g,
      (_match, escaped, single, double) => escaped ?? single ?? double);
    for (let i = 0; i < raw.length; i++) {
      const token = raw[i];
      if (/^(?:&>>?|\d*>(?:&|>|\|)?)$/.test(token)) {
        const target = unquote(raw[++i] ?? "");
        // >& also duplicates, moves, or closes a file descriptor.
        if (!token.endsWith(">&") || !/^(?:\d+-?|-)$/.test(target)) targets.push(target);
      } else words.push(unquote(token));
    }

    for (const [i, word] of words.entries()) {
      const name = basename(word);
      if (name !== "git" && name !== "gh") continue;
      const args = words.slice(i + 1);
      let gitCwd = cwd;
      while (args[0]?.startsWith("-")) {
        const option = args.shift()!;
        if (name === "git" && option === "-C") {
          gitCwd = bashPath(gitCwd, args.shift() ?? "");
        } else if (["-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "-R", "--repo"].includes(option)) {
          args.shift();
        }
      }
      const subcommand = args.shift();
      if (name === "gh") {
        if (subcommand === "pr" && args[0] === "merge") return { reason: "blacksmith: only the owner merges PRs" };
        continue;
      }
      const flags = options(args);
      if (subcommand === "push" && (shortFlag(args, "f") || flags.some((arg) => /^--force(?:-with-lease)?(?:=|$)/.test(arg)) || args.some((arg) => arg.startsWith("+")))) {
        return { reason: "blacksmith: force-push is not allowed" };
      }
      if ((subcommand === "add" && (shortFlag(args, "A") || shortFlag(args, "u") ||
           flags.includes("--all") || flags.includes("--update") || args.some((arg) => /^(?:\.\/?|\*|:\/)$/.test(arg)))) ||
          (subcommand === "commit" && (shortFlag(args, "a") || flags.includes("--all")))) {
        return { reason: "blacksmith: stage explicit paths, not all changes" };
      }
      if (subcommand && ["checkout", "restore", "rm", "mv"].includes(subcommand)) {
        for (const arg of args.filter((arg) => !arg.startsWith("-"))) {
          const reason = protectedWrite(gitCwd, arg);
          if (reason) return { reason };
        }
      }
      confirm ||= (subcommand === "reset" && flags.includes("--hard")) ||
        (subcommand === "clean" && (shortFlag(args, "f") || flags.includes("--force"))) ||
        (subcommand === "push" && (shortFlag(args, "d") || flags.includes("--delete") || args.some((arg) => /^:.+/.test(arg)))) ||
        (subcommand === "branch" && shortFlag(args, "D")) ||
        ((subcommand === "checkout" || subcommand === "restore") && args.some((arg) => /^\.\/?$/.test(arg)));
    }

    // Skip common shell prefixes for non-Git commands without matching prose arguments.
    let head = 0;
    while (head < words.length) {
      if (/^[a-zA-Z_]\w*\+?=/.test(words[head]) ||
          /^(?:then|else|do|if|elif|while|until|!|\{|command|env|time|nohup)$/.test(words[head])) head++;
      else if (basename(words[head]) === "sudo") { confirm = true; head++; }
      else if (words[head] === "timeout" && /^\d/.test(words[head + 1] ?? "")) head += 2;
      else break;
    }
    const name = basename(words[head] ?? "");
    const args = words.slice(head + 1);
    const flags = options(args);
    const output = name === "dd" ? args.find((arg) => arg.startsWith("of="))?.slice(3) : undefined;
    if (["tee", "touch", "truncate", "rm", "mv"].includes(name) ||
        (name === "sed" && flags.some((arg) => /^(?:-[nEr]*i|--in-place(?:=|$))/.test(arg))) ||
        (name === "perl" && flags.some((arg) => /^-[np]*i/.test(arg)))) {
      targets.push(...args);
    }
    if (["cp", "ln", "rsync"].includes(name)) targets.push(destination(args));
    if (output) targets.push(output);
    for (const target of targets) {
      const reason = protectedWrite(cwd, target);
      if (reason) return { reason };
    }

    confirm ||= (name === "rm" && (shortFlag(args, "r") || shortFlag(args, "R") || flags.includes("--recursive"))) ||
      /^mkfs(?:\.|$)/.test(name) || output !== undefined ||
      ((name === "chmod" || name === "chown") && (shortFlag(args, "R") || flags.includes("--recursive")));
    if ((name === "cd" || name === "pushd") && args[0]) cwd = bashPath(cwd, args[0]);
  }
  if (confirm) return "confirm";
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event, ctx) => {
    if (event.toolName === "bash" && typeof event.input.command === "string") {
      const command = event.input.command;
      const decision = bashDecision(command, ctx.cwd);
      if (decision === "confirm") {
        if (!ctx.hasUI) return { block: true, reason: "blacksmith: dangerous command blocked (no UI for confirmation)" };
        if (!await ctx.ui.confirm("Allow dangerous command?", command)) {
          return { block: true, reason: "blacksmith: dangerous command not approved" };
        }
      } else if (decision) {
        return { block: true, reason: decision.reason };
      }
    } else if ((event.toolName === "edit" || event.toolName === "write") &&
               typeof event.input.path === "string" && protectedPath.test(absolutePath(ctx.cwd, event.input.path))) {
      return { block: true, reason: `blacksmith: writes to ${event.input.path} are not allowed` };
    }
  });
}
