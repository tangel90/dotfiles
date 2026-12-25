---
name: sketch-workflow
description: Draw a described or proposed workflow (agents, scripts, people, hand-offs, where state lives) as a diagram page and show it to Thomas in terminal-browser. Use for /sketch-workflow, or when he asks to see, sketch, draw or visualise a workflow, pipeline or agent setup.
---

# Sketch a workflow

A page in `~/sketches/` with Mermaid diagrams, checked in a headless browser, then opened for Thomas in terminal-browser. Mermaid lays the boxes out, so nothing overlaps; don't hand-place SVG unless he asks.

The script is `~/.agents/skills/sketch-workflow/scripts/sketch` (below: `sketch`). Its `check` and `show` need agent-browser, terminal-browser and herdr, which are on the VPS. On another machine, write the page there, then `scp` it to `vps:sketches/` and run `ssh vps ~/.agents/skills/sketch-workflow/scripts/sketch check|show ~/sketches/<file>`.

## Steps

1. **Pin down the workflow** in a few lines for yourself: the actors (people, agents, scripts, services), the steps in order, each hand-off and what travels in it, where the state lives, and which parts are new compared with today. Unclear points become "Still open" items, not guesses.
2. `sketch new <topic>` prints the new file's path.
3. **Fill it in.** Replace `{{TITLE}}` (twice) with the finding, such as "Tickets move without a lead waiting in a pane", and `{{SUMMARY}}` with two or three sentences. Then add sections, copied from the `<template id="example">` block in the file, and delete that block:
   - **The parts**: one flowchart of who talks to whom: `flowchart TB`, or `LR` for a chain of five nodes or fewer (a wide `LR` chart shrinks its labels until they can't be read). At most about 12 nodes; group a machine or a team in a `subgraph`. Label every arrow with what happens ("appends", "starts", "reports done"). Mark new parts with `classDef new stroke:#ff4f00,stroke-width:2.5px`, and say so in the caption.
   - **The order of hand-offs**, when it matters: a `sequenceDiagram`, at most about 12 messages; `alt` and `loop` blocks for branches and review rounds.
   - **Who acts, step by step**, when people and machines take turns: the `steps` list with a `you`, `script` or `model` badge.
   - **Still open**: the questions from step 1.
   Mermaid syntax: put a label in quotes when it has brackets, a colon or a slash (`a["lead start / ship"]`); `<br>` breaks a line; node ids are plain words.
4. `sketch check <file>` prints `ok` or the Mermaid error, then two screenshots. Fix an error and check again. Read both screenshots once: diagram text must be readable at the 1200 px width. A diagram that is too wide, tiny text or a cut-off label gets one fix (shorter labels, `TB` instead of `LR`, a subgraph).
5. `sketch show <file>` opens a herdr tab "sketch" with the page in terminal-browser. Run it only when Thomas called the skill or asked to see the sketch: this is the one exception to the agent-browser skill's rule against opening terminal-browser. Otherwise give him the command.
6. Reply with the path and one line on what the sketch shows. Changes he asks for go into the same file; `check` it again, and in his open tab he reloads the page with ctrl+r. The template scrolls with `d`/`u` (half a page), `j`/`k`, `gg` and `G`, since terminal-browser has no scroll keys of its own. When he is done, close the tab with `terminal-browser shutdown`.
