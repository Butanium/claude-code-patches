# artifact-lease

Lets a session update an artifact it has not read, without re-reading it, when the live version is
still the one this machine last published from the same local file.

## The problem

Claude Code refuses a publish with `url` from a conversation that has neither read nor published that
artifact. The refusal hands the live page over so the model can merge: the whole page when it is
under about 50k characters (even when nothing changed), a diff when the page is larger and the diff
fits, otherwise a saved copy with "Read every line of that file" before the version counts as viewed.
A later session that regenerates a 250 KB report from a script therefore pays tens of thousands of
tokens to re-read a page that is exactly what an earlier session published from the same file. The
tool description also tells models to read first, which costs the same even when publishing directly
would have gone through.

## What the mod does

It keeps a ledger in the plugin's store, shared by every session on the machine: for each
(artifact url, real path of the published file), the version last published from that file and
whether that chain of versions is **clean**, i.e. never replaced a version someone else made.

- A `tool.call` hook on `Artifact` publishes. When core refuses one as unread, and the live version
  id is still the clean ledger version for that file, the hook publishes again with `force: true`.
  Only the second call's messages are kept, so the refused page never enters the context; the model
  reads one added line, "Published without re-reading: …". Otherwise the model gets core's refusal
  unchanged.
- No lease when: the chain is not clean, the live version differs, the call carries `edits`
  (core's own base check handles those) or `force`, the last publisher of the file is another loop of
  this process or another session that is busy right now, or the permission check of the forced call
  is anything but a plain allow (so no dialog ever shows a forced publish).
- A `tool.describe` hook rewrites the description's "Claude first reads the artifact" advice into
  "publish directly when you have the file it was last published from; otherwise read first".

### When a chain is clean

A publish from file F extends F's clean chain when the version it replaced is F's clean ledger version.
The replaced version is this loop's own last publish of F when nothing was refused in between (core
then published under the server's version precondition), otherwise the live version id read just
before the call (`read` with `path: "index.html"`, a mod-internal call: no transcript row, and it does
not count as viewing), otherwise the version numbers. A file with no entry starts a clean chain at its
first publish. Anything else is recorded dirty, and a dirty entry stays dirty: someone else's content
may be in it, and a later regeneration of F would drop it without a check.

## What it trades

All Claude sessions on the machine that publish the same file count as one writer, as a single session
already does. A session that regenerates F drops hand edits that an earlier session published from F,
without a check. The guard still applies to other machines, edits saved from inside the page, other
local paths (another worktree, a scratchpad copy), and any artifact whose chain from F ever replaced
someone else's version.

Between core's fetch of the live version and the forced publish there is no server precondition. The
window is about a second in bypassPermissions; a version that lands in it is replaced, reported to the
model, kept in the artifact's history, and marks the chain dirty.

## Fragility

The hook matches result wording ("Published … (Version N, version id V)", the refusal's first
sentence, "from version V" in a `read` with `path`). When the wording changes it falls back to stock
behaviour, which no warning reports, so run the checks after a Claude Code update:

- `node --experimental-strip-types test_ledger.mts`: the chain rule and the wording the hook parses
  (2.1.321 texts).
- `python3 test_live.py --binary <claude>`: fresh `-p` sessions against a real private test artifact
  (created on the first run, its link kept in `~/.cache/artifact-lease-test.json`); a lease, an
  unchanged republish, and a chain that replaced another file's version getting core's refusal.
  A few haiku turns.

## Install

```sh
claude plugin marketplace add /path/to/claude-code-patches/mods
claude plugin install artifact-lease@claude-code-patches
```
