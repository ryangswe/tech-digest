# What I already have

The reviewer measures each item against this file, so its cards can say "this would replace X",
"you already do this" or "this fits project Y". `interests.md` says what to show; this file says
what I'm working with. Edit freely.

**This repository is public**, so this file describes each project only as far as its public
README or site does. Nothing here is secret.

## Projects

<!-- One line per project, as `- Name: description`. Card `fits` values must be one of these
names, exactly; techdigest/cards.py reads this section. -->

- Claude Code workflow: how I work day to day: Claude Code in the desktop app and CLI, cloud scheduled tasks, subagents, skills, plans and review gates.
- workflow kit: agent-workflow (called claude-workflow until December 2026), the repo-committed kit (agents, skills, branch guard, decisions record, check) installed in my repos at light or full level. Works with Claude Code and Google's Antigravity.
- RiftSight: Chrome extension, relay backend and web tools that make Riftbound gameplay video interactive (deck tracker, hover cards on streams, card recognition).
- riftsight-vision: now called TabletopCV: open weights, labels and tools for recognising trading cards in gameplay video (small vision models, ONNX, in-browser inference).
- Kenbunshoku: Chrome and Firefox extension: hover a One Piece Card Game card in a Twitch or YouTube stream to see it. Looking for a maintainer.
- DuelSight: the same hover-a-card extension for Yu-Gi-Oh! videos and streams, on the Chrome Web Store and Firefox Add-ons.
- StackDepth: an early-stage product (not public yet) about learning to engineer alongside AI coding tools.
- Vantle: turns decision logic in code into flowcharts, checked against the real code by tests; early prototype in TypeScript.
- cardvision-hq: my coordination repo: a daily standup page built by a scheduled agent run, and a cross-project calendar.
- tech-digest: this daily digest: a stdlib-Python fetch, Claude picks, GitHub Action delivery.

## Depends on

<!-- What my projects rely on, so that an item can be judged by whether it changes something here.
One line each: `- Name [other names]: projects. What for.` The projects are names from
`## Projects`, exactly. Drafted from the projects' public READMEs; anything private is left out. -->

### Agent tools

- Claude Code [claude-code]: Claude Code workflow, workflow kit, tech-digest. Subagents, skills, hooks, plugins, permission rules and worktrees; the kit is built on them.
- Claude Code scheduled tasks [scheduled tasks, Claude Code routines, Claude Code on the web, cloud sessions]: tech-digest, Claude Code workflow, cardvision-hq. The digest and the standup run in them, including their network and git access.
- Claude models [Claude Opus, Claude Sonnet, Claude Haiku, Claude Fable]: workflow kit, Vantle, tech-digest. New, retired or repriced models; each of the kit's agent files names one.
- Claude API [Anthropic API, Anthropic's API, Claude Platform]: Vantle. Labels charts and writes the tests that check them; paid per use.
- Antigravity [Google Antigravity]: workflow kit. Its hooks, subagents, rules and skills folders.

### Browser extensions

- Chrome extensions [Chrome extension, Manifest V3, MV3]: Kenbunshoku, DuelSight, RiftSight, riftsight-vision. The extension platform and its permissions.
- Chrome Web Store: Kenbunshoku, DuelSight. Listing, review and program policies.
- Firefox Add-ons [Firefox add-on, Firefox extension, WebExtensions, addons.mozilla.org, AMO]: Kenbunshoku, DuelSight. Listing, signing and add-on policies; both need Firefox 148 or later.
- YouTube: Kenbunshoku, DuelSight. Only its watch page and video player, which the card hover works on.
- Twitch: Kenbunshoku, DuelSight. Only its stream page and video player, which the card hover works on.
- Master Duel: DuelSight. How its screens show cards, which DuelSight recognises.
- Dueling Book: DuelSight. How its screens show cards, which DuelSight recognises.

### In-browser vision

- ONNX Runtime Web [onnxruntime-web, onnxruntime, ONNX Runtime]: riftsight-vision, Kenbunshoku, DuelSight, RiftSight. Runs the recognition models in the browser.
- WebGPU: riftsight-vision, Kenbunshoku, DuelSight, RiftSight. One of the two ways the models run.
- WebAssembly [wasm]: riftsight-vision, Kenbunshoku, DuelSight, RiftSight. The other way, on the CPU.
- DINOv2: riftsight-vision. The card recogniser starts from its small weights.
- YOLOX: riftsight-vision. The card and hand detectors start from its weights.

### Hosting, publishing and languages

- GitHub Actions: tech-digest, riftsight-vision. Delivers the digest; runs tests and releases.
- GitHub Issues: tech-digest. An issue is how the digest reaches my email.
- Hugging Face Hub [Hugging Face, huggingface.co]: Kenbunshoku. Only the hosting of its models and labels.
- PyPI [pypi.org]: riftsight-vision. Publishes the Python package.
- npm registry [npm, npmjs.com]: riftsight-vision. Only publishing: it hosts the browser package.
- TypeScript [tsconfig]: Vantle. It reads TypeScript code to draw its charts.

### Card data and game publishers

- YGOPRODeck: DuelSight. Card data.
- Yugipedia: DuelSight. Card names and texts in other languages, under CC BY-SA 4.0.
- optcgapi.com [OPTCG API]: Kenbunshoku. The fallback for card pictures.
- Riot Games [Riot, Riftbound]: RiftSight, riftsight-vision. Only its rules on fan projects, tools and card images.
- Bandai [One Piece Card Game, One Piece TCG]: Kenbunshoku, riftsight-vision. Only its rules on fan projects, tools and card images.
- Konami [Yu-Gi-Oh!, Yu-Gi-Oh, Yugioh]: DuelSight, riftsight-vision. Only its rules on fan projects, tools and card images.
- The Pokémon Company [Pokémon TCG, Pokemon TCG]: riftsight-vision. Only its rules on fan projects, tools and card images.

## How I build

- Solo developer. Claude Code does most of the implementation; I plan, review and merge.
- Agents work on branches, never on main; I merge. Plans before code for anything multi-step,
  with a fresh-context reviewer before "done".
- Stack: TypeScript (extensions, web tools), Python (tooling, data, ML), Chrome extensions
  (Manifest V3, side panel), ONNX Runtime Web and wasm for in-browser vision.
- Scheduled cloud tasks for recurring work: this digest, the cardvision-hq standup.

## Already tried, or ruled out

<!-- Things a card shouldn't suggest again. The weekly issue's "done" and "not for me" ticks
propose additions here by PR. -->

- Gradientless (CI for agent harnesses): archived for the foreseeable future; don't suggest reviving it.
