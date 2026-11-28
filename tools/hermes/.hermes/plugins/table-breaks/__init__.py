"""table-breaks: keep narrow-pane tables readable in Hermes' render mode.

A Markdown table wider than the pane is rewritten by
agent.markdown_tables._render_vertical as "Header: value" lines with a
"───" rule between rows (Hermes 0.23). With
display.final_response_markdown: render, that text then goes through
rich's Markdown, which joins consecutive plain lines into one paragraph:
every row and rule ran together into a single wrapped block.

This wraps _render_vertical so each line but the last ends in a Markdown
hard break (two trailing spaces); the strip and raw modes only gain
invisible trailing spaces. It patches a private function, so a Hermes
update can rename it: then register() finds nothing and Hermes' own
output comes back. Stowed from dotfiles tools/hermes; enabled under
plugins.enabled in ~/.hermes/config.yaml.
"""

from __future__ import annotations


def _wrap(original):
    def render_vertical(*args, **kwargs):
        lines = original(*args, **kwargs)
        return [line.rstrip() + "  " for line in lines[:-1]] + lines[-1:]

    render_vertical._table_breaks = True
    return render_vertical


def register(ctx):
    try:
        from agent import markdown_tables
    except Exception:
        return
    fn = getattr(markdown_tables, "_render_vertical", None)
    if callable(fn) and not getattr(fn, "_table_breaks", False):
        markdown_tables._render_vertical = _wrap(fn)
