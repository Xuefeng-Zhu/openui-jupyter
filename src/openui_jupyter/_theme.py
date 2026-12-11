"""Styles scoped to OpenUI widget trees in notebook frontends."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChartColors:
    foreground: str
    background: str
    border: str
    marks: tuple[str, ...]


LIGHT_CHART = ChartColors(
    "#24262b", "#ffffff", "#c9ced6",
    ("#4775d1", "#129483", "#d36b2d", "#8a60c5", "#c75079", "#4382a5"),
)
DARK_CHART = ChartColors(
    "#eef0f5", "#24262b", "#686e7a",
    ("#82a8fa", "#53d0bd", "#ed9b68", "#ba9aef", "#f68aac", "#79c9e8"),
)

STYLE = """
<style>
.openui-renderer {
  color-scheme: light dark;
  --openui-fg: var(--jp-ui-font-color0, var(--vscode-editor-foreground, CanvasText));
  --openui-bg: var(--jp-layout-color0, var(--vscode-editor-background, Canvas));
  --openui-panel: var(--jp-layout-color1, var(--vscode-editorWidget-background, Canvas));
  --openui-muted: var(--jp-ui-font-color2, var(--vscode-descriptionForeground, GrayText));
  --openui-border: var(--jp-border-color2, var(--vscode-widget-border, color-mix(in srgb, CanvasText 22%, Canvas)));
  --openui-accent: var(--jp-brand-color1, var(--vscode-textLink-foreground, LinkText));
  --openui-danger: var(--jp-error-color1, var(--vscode-errorForeground, light-dark(#a72236, #ff9a9f)));
  --openui-success: var(--jp-success-color1, var(--vscode-testing-iconPassed, light-dark(#217347, #78d7a8)));
  --openui-warning: var(--jp-warn-color1, var(--vscode-editorWarning-foreground, light-dark(#8b5500, #f6c76e)));
  --openui-code-font: var(--jp-code-font-family, var(--vscode-editor-font-family, monospace));
  color: var(--openui-fg);
  padding: .25rem 0;
}
[data-jp-theme-light="false"] .openui-renderer,
.vscode-dark .openui-renderer, .vscode-high-contrast .openui-renderer { color-scheme: dark; }
[data-jp-theme-light="true"] .openui-renderer,
.vscode-light .openui-renderer { color-scheme: light; }
.openui-renderer.openui-theme-light, .openui-renderer.openui-theme-dark {
  --openui-fg: CanvasText;
  --openui-bg: Canvas;
  --openui-panel: Canvas;
  --openui-muted: GrayText;
  --openui-border: color-mix(in srgb, CanvasText 22%, Canvas);
  --openui-accent: LinkText;
}
.openui-renderer.openui-theme-light { color-scheme: light; }
.openui-renderer.openui-theme-dark { color-scheme: dark; }
.openui-renderer .openui-box {
  --openui-gap: .65rem;
  box-sizing: border-box;
  gap: var(--openui-gap);
  min-width: 0;
}
.openui-renderer .openui-gap-none { --openui-gap: 0; }
.openui-renderer .openui-gap-xs { --openui-gap: .25rem; }
.openui-renderer .openui-gap-s { --openui-gap: .45rem; }
.openui-renderer .openui-gap-l { --openui-gap: 1rem; }
.openui-renderer .openui-gap-xl { --openui-gap: 1.4rem; }
.openui-renderer .openui-gap-2xl { --openui-gap: 2rem; }
.openui-renderer .openui-justify-evenly { justify-content: space-evenly; }
.openui-renderer .openui-card {
  flex: 1 1 auto;
  border: 1px solid var(--openui-border);
  border-radius: .65rem;
  background: var(--openui-panel);
  padding: .95rem;
  box-sizing: border-box;
  min-width: min(100%, 14rem);
}
.openui-renderer .openui-card-sunk {
  background: color-mix(in srgb, var(--openui-fg) 5%, var(--openui-bg));
}
.openui-renderer .openui-modal-open {
  position: fixed;
  inset: 50% auto auto 50%;
  transform: translate(-50%, -50%);
  z-index: 10000;
  margin: 0;
  width: min(var(--openui-modal-width, 34rem), 90vw);
  max-height: 85vh;
  overflow: auto;
  color: var(--openui-fg);
}
.openui-renderer .openui-modal-sm { --openui-modal-width: 24rem; }
.openui-renderer .openui-modal-lg { --openui-modal-width: 48rem; }
.openui-renderer .openui-modal::backdrop { background: rgb(0 0 0 / .48); }
.openui-renderer .openui-card-block { gap: .75rem; min-width: 0; }
.openui-renderer .openui-card-block > * { flex: 1 0 min(12rem, 100%); min-width: 0; }
.openui-renderer .openui-heading { margin: 0; line-height: 1.3; }
.openui-renderer .openui-muted { color: var(--openui-muted); }
.openui-renderer .openui-small { font-size: .9em; }
.openui-renderer .openui-large { font-size: 1.2em; }
.openui-renderer .openui-strong { font-weight: 650; }
.openui-renderer .openui-markdown { line-height: 1.5; overflow-wrap: anywhere; }
.openui-renderer .openui-markdown > :first-child { margin-top: 0; }
.openui-renderer .openui-markdown > :last-child { margin-bottom: 0; }
.openui-renderer .openui-markdown img,
.openui-renderer .widget-output img,
.openui-renderer .openui-image { max-width: 100%; height: auto; }
.openui-renderer .openui-image { display: block; border-radius: .4rem; }
.openui-renderer .openui-thumbnail { width: 3.5rem; aspect-ratio: 1; object-fit: cover; }
.openui-renderer .openui-gallery { display: flex; flex-wrap: wrap; gap: .5rem; }
.openui-renderer .openui-gallery img { width: min(12rem, 100%); object-fit: cover; }
.openui-renderer .openui-icon { display: inline-block; vertical-align: middle; }
.openui-renderer .openui-icon-text { display: flex; align-items: flex-start; gap: .5rem; }
.openui-renderer .openui-icon-text-vertical { flex-direction: column; }
.openui-renderer .openui-icon-badge {
  display: inline-flex;
  padding: .2em;
  border-radius: .3rem;
  background: color-mix(in srgb, var(--openui-tone, var(--openui-muted)) 12%, var(--openui-bg));
}
.openui-renderer .openui-tag {
  display: inline-block;
  font-size: .9em;
  border-radius: 1rem;
  padding: .1em .65em;
}
.openui-renderer .openui-tag .openui-icon { margin-inline-end: .3em; }
.openui-renderer .openui-tag, .openui-renderer .openui-callout {
  --openui-tone: var(--openui-muted);
  background: color-mix(in srgb, var(--openui-tone) 12%, var(--openui-bg));
}
.openui-renderer .openui-info { --openui-tone: var(--openui-accent); }
.openui-renderer .openui-danger { --openui-tone: var(--openui-danger); }
.openui-renderer .openui-warning { --openui-tone: var(--openui-warning); }
.openui-renderer .openui-success { --openui-tone: var(--openui-success); }
.openui-renderer .openui-callout {
  padding: .65rem .8rem;
  border-inline-start: .25rem solid var(--openui-tone);
  border-radius: .25rem;
}
.openui-renderer .openui-callout p { margin: .25em 0 0; }
.openui-renderer .openui-metric { font-size: 1.55em; font-variant-numeric: tabular-nums; }
.openui-renderer .openui-code, .openui-renderer .openui-markdown pre {
  background: var(--openui-panel);
  border: 1px solid var(--openui-border);
  border-radius: .4em;
  padding: .75rem;
  overflow: auto;
}
.openui-renderer code { font-family: var(--openui-code-font); }
.openui-renderer .openui-separator { margin: .3em 0; border: 0; border-top: 1px solid var(--openui-border); }
.openui-renderer .openui-separator.openui-vertical { height: 1.4em; border-top: 0; border-left: 1px solid var(--openui-border); }
.openui-renderer .openui-list-row { align-items: center; gap: .55rem; }
.openui-renderer .openui-step { color: var(--openui-accent); font-weight: 650; }
.openui-renderer .openui-entity { display: flex; justify-content: space-between; gap: 1em; }
.openui-renderer .openui-table { width: 100%; overflow: auto; }
.openui-renderer .openui-table table { width: 100%; border-collapse: collapse; }
.openui-renderer .openui-table :is(th, td, .openui-table-header, .openui-table-cell) {
  box-sizing: border-box;
  margin: 0;
  padding: .35em .55em;
  border-bottom: 1px solid var(--openui-border);
  overflow-wrap: anywhere;
}
.openui-renderer .openui-table-header { background: var(--openui-panel); }
.openui-renderer .openui-table th { background: var(--openui-panel); text-align: start; }
.openui-renderer .openui-field-error { color: var(--openui-danger); }
.openui-renderer .openui-form-control { gap: .15rem; }
.openui-renderer .openui-form-control :is(.widget-label, .openui-choice-label),
.openui-renderer .openui-cell-editor .widget-label {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
.openui-renderer .openui-button { min-height: 2em; padding: .25em .75em; white-space: normal; }
.openui-renderer .openui-icon-control { position: relative; width: fit-content; overflow: visible; }
.openui-renderer .openui-icon-control-button { padding-inline-start: 1.8rem; }
.openui-renderer .openui-icon-control > .openui-control-icon {
  position: absolute;
  inset-inline-start: .6rem;
  top: 50%;
  transform: translateY(-50%);
  pointer-events: none;
  margin: 0;
  line-height: 0;
}
.openui-renderer .openui-icon-only > .openui-button {
  font-size: 0;
  min-width: 2rem;
  min-height: 2rem;
  padding: 0;
}
.openui-renderer .openui-icon-only > .openui-control-icon {
  inset-inline: 0;
  text-align: center;
}
.openui-renderer .openui-icon-only > .mod-primary + .openui-control-icon {
  color: var(--jp-ui-inverse-font-color0, white);
}
.openui-renderer .openui-pending { color: var(--openui-muted); min-height: 1.4em; }
</style>
"""
