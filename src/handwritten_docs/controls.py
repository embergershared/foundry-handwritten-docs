"""The filter controls every page shares: the multi-select and the text field with a clear cross.

Reuse these for any new filter. `compare.py` embeds them in its one-file page; `reader.py` serves
them as files. The script only defines `Controls`; each page says what a change does.
"""

from html import escape

CONTROLS_CSS = """
.multi,.search { position:relative; }
.multi>button,.search input { font:inherit; color:var(--cp-text); background:var(--cp-surface);
border:1px solid var(--cp-border-strong); border-radius:8px; padding:8px 12px; }
.search input { width:17rem; padding-right:36px; }
.search button { position:absolute; right:4px; top:50%; transform:translateY(-50%); border:0;
background:none; color:var(--cp-text-muted); font-size:1.25rem; width:28px; height:28px;
cursor:pointer; }
.multi>div { position:absolute; z-index:1; top:calc(100% + 4px); left:0; min-width:100%;
width:max-content; background:var(--cp-surface); border:1px solid var(--cp-border-strong);
border-radius:8px; padding:8px; box-shadow:var(--cp-shadow); }
.multi label { display:block; padding:6px 8px; cursor:pointer; }
[hidden] { display:none !important; }
@media (max-width:640px) { .multi { position:static; }
.multi>div { left:0; right:0; width:auto; } }
:focus-visible { outline:2px solid var(--cp-link); outline-offset:2px; }
"""

CONTROLS_SCRIPT = """const Controls = {
  // Calls onChange(name, set of ticked values, or null for All), once at the start too.
  // Returns a function that puts the filter back to All.
  multiSelect(multi, onChange) {
    const button = multi.querySelector("button");
    const list = multi.querySelector("div");
    const [all, ...boxes] = multi.querySelectorAll("input");
    const open = (value) => {
      list.hidden = !value;
      button.setAttribute("aria-expanded", String(value));
    };
    const update = () => {
      const ticked = boxes.filter((b) => b.checked);
      all.checked = ticked.length === 0;
      button.querySelector("span").textContent = ticked.length === 0 ? "All"
        : ticked.length === 1 ? ticked[0].parentElement.textContent.trim()
        : `${ticked.length} selected`;
      onChange(multi.dataset.name, ticked.length ? new Set(ticked.map((b) => b.value)) : null);
    };
    const reset = () => {
      boxes.forEach((b) => { b.checked = false; });
      update();
    };
    button.addEventListener("click", () => open(list.hidden));
    all.addEventListener("change", reset);
    boxes.forEach((b) => b.addEventListener("change", update));
    multi.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !list.hidden) { open(false); button.focus(); }
    });
    document.addEventListener("click", (event) => {
      if (!multi.contains(event.target)) open(false);
    });
    multi.addEventListener("focusout", (event) => {
      if (event.relatedTarget && !multi.contains(event.relatedTarget)) open(false);
    });
    update();
    return reset;
  },
  // Calls onChange(text) at each change, once at the start too.
  textFilter(search, onChange) {
    const text = search.querySelector("input");
    const clear = search.querySelector("button");
    const update = () => {
      clear.hidden = !text.value;
      onChange(text.value);
    };
    text.addEventListener("input", update);
    clear.addEventListener("click", () => { text.value = ""; update(); text.focus(); });
    update();
  },
};
"""


def multi_select(name: str, label: str, options: dict[str, str]) -> str:
    """A filter on a fixed list of values: All, then one checkbox per value."""
    boxes = "".join(
        f'<label><input type="checkbox" value="{escape(value)}"> {escape(title)}</label>'
        for value, title in options.items()
    )
    return (
        f'<div class="multi" data-name="{name}"><button type="button" aria-expanded="false" '
        f'aria-controls="{name}-list">{escape(label)}: <span>All</span> ▾</button>'
        f'<div id="{name}-list" role="group" aria-label="{escape(label)}" hidden>'
        f'<label><input type="checkbox" checked> All</label>{boxes}</div></div>'
    )


def text_filter(label: str, placeholder: str) -> str:
    """A text filter with its clear cross."""
    return (
        '<div class="search"><input id="text" type="text" autocomplete="off" '
        f'placeholder="{escape(placeholder)}" aria-label="{escape(label)}">'
        '<button id="clear" type="button" aria-label="Clear text filter" hidden>×</button></div>'
    )
