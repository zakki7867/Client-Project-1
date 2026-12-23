/* Zero-dependency searchable combobox enhancer for Customer & Invoice <select> fields.
 * Keeps the native <select> in the DOM for normal form POST, validation, and JS listeners.
 */
(function () {
  "use strict";

  const SELECTOR = 'select[name="customer"], select[name="invoice"], select[data-searchable="1"]';

  function enhanceSelect(select) {
    if (!select || select.dataset.msSearchReady === "1") return;
    select.dataset.msSearchReady = "1";

    const fieldName = (select.getAttribute("name") || "").toLowerCase();
    const isRequired = select.hasAttribute("required");
    const placeholder =
      select.dataset.searchPlaceholder ||
      (fieldName === "invoice"
        ? "Search invoice # or customer..."
        : fieldName === "customer"
        ? "Search customer name, code, phone..."
        : "Type to search...");

    // Wrapper sits where the original <select> lived
    const wrap = document.createElement("div");
    wrap.className = "ms-ss-wrap relative w-full";
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);

    // Hide native select visually while keeping it focusable/submittable for HTML5 required validation
    select.style.position = "absolute";
    select.style.opacity = "0";
    select.style.pointerEvents = "none";
    select.style.width = "100%";
    select.style.height = "100%";
    select.style.top = "0";
    select.style.left = "0";
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");

    const inputRow = document.createElement("div");
    inputRow.className = "relative flex items-center w-full";

    const input = document.createElement("input");
    input.type = "text";
    input.autocomplete = "off";
    input.placeholder = placeholder;
    input.className = "ms-ss-input pr-14";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.title = "Clear selection";
    clearBtn.setAttribute("aria-label", "Clear selection");
    clearBtn.textContent = "×";
    clearBtn.className =
      "ms-ss-clear hidden absolute right-7 top-1/2 -translate-y-1/2 px-1.5 text-slate-400 hover:text-rose-600 font-bold text-base leading-none cursor-pointer";

    const arrow = document.createElement("span");
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "▾";
    arrow.className =
      "ms-ss-arrow absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none text-xs";

    const list = document.createElement("div");
    list.setAttribute("role", "listbox");
    list.className =
      "ms-ss-list hidden absolute z-50 left-0 right-0 mt-1 max-h-60 overflow-y-auto bg-white border border-slate-300 rounded-lg shadow-lg text-sm";

    inputRow.appendChild(input);
    inputRow.appendChild(clearBtn);
    inputRow.appendChild(arrow);
    wrap.appendChild(inputRow);
    wrap.appendChild(list);

    let activeIndex = -1;
    let visibleItems = [];

    function selectedOption() {
      return select.selectedIndex >= 0 ? select.options[select.selectedIndex] : null;
    }

    function syncInputFromSelect() {
      const opt = selectedOption();
      if (opt && opt.value !== "") {
        input.value = opt.textContent.trim();
        clearBtn.classList.remove("hidden");
      } else {
        input.value = "";
        clearBtn.classList.add("hidden");
      }
    }

    function closeList() {
      list.classList.add("hidden");
      input.setAttribute("aria-expanded", "false");
      activeIndex = -1;
    }

    function selectOption(opt) {
      select.value = opt.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      syncInputFromSelect();
      closeList();
    }

    function highlightItem(idx) {
      visibleItems.forEach((el, i) => {
        if (i === idx) {
          el.classList.add("bg-sky-100", "text-sky-900");
          el.scrollIntoView({ block: "nearest" });
        } else {
          el.classList.remove("bg-sky-100", "text-sky-900");
        }
      });
      activeIndex = idx;
    }

    function renderOptions(query) {
      const q = (query || "").trim().toLowerCase();
      list.innerHTML = "";
      visibleItems = [];
      activeIndex = -1;

      const options = Array.from(select.options);
      const matches = options.filter((opt) => {
        if (opt.value === "") return !q && !isRequired;
        if (!q) return true;
        return opt.textContent.toLowerCase().includes(q) || opt.value.toLowerCase() === q;
      });

      if (matches.length === 0) {
        const empty = document.createElement("div");
        empty.className = "px-3 py-2.5 text-slate-400 text-xs text-center";
        empty.textContent = "No matches found";
        list.appendChild(empty);
      } else {
        matches.slice(0, 150).forEach((opt) => {
          const item = document.createElement("button");
          item.type = "button";
          item.setAttribute("role", "option");
          const isCurrent = opt.value === select.value && opt.value !== "";
          item.className =
            "w-full text-left px-3 py-2 border-b border-slate-100 last:border-b-0 hover:bg-sky-50 transition cursor-pointer " +
            (opt.value === "" ? "text-slate-400 italic " : "text-slate-800 ") +
            (isCurrent ? "bg-sky-50 font-semibold " : "");
          item.textContent = opt.value === "" ? (opt.textContent.trim() || "— None —") : opt.textContent.trim();
          item.addEventListener("mousedown", (e) => {
            e.preventDefault();
            selectOption(opt);
          });
          list.appendChild(item);
          visibleItems.push(item);
        });
      }

      list.classList.remove("hidden");
      input.setAttribute("aria-expanded", "true");
    }

    input.addEventListener("focus", () => {
      renderOptions("");
      input.select();
    });

    input.addEventListener("input", () => {
      renderOptions(input.value);
      clearBtn.classList.toggle("hidden", input.value === "" && select.value === "");
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (list.classList.contains("hidden")) renderOptions(input.value);
        if (visibleItems.length) highlightItem(Math.min(activeIndex + 1, visibleItems.length - 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (visibleItems.length) highlightItem(Math.max(activeIndex - 1, 0));
      } else if (e.key === "Enter") {
        if (!list.classList.contains("hidden")) {
          e.preventDefault();
          const idx = activeIndex >= 0 ? activeIndex : 0;
          if (visibleItems[idx]) visibleItems[idx].dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
        }
      } else if (e.key === "Escape") {
        closeList();
        syncInputFromSelect();
      }
    });

    input.addEventListener("blur", () => {
      setTimeout(() => {
        closeList();
        syncInputFromSelect();
      }, 150);
    });

    clearBtn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const blankOpt = Array.from(select.options).find((o) => o.value === "");
      if (blankOpt) {
        select.value = "";
      } else {
        select.selectedIndex = -1;
      }
      select.dispatchEvent(new Event("change", { bubbles: true }));
      input.value = "";
      clearBtn.classList.add("hidden");
      renderOptions("");
      input.focus();
    });

    // Keep synced when external JS changes <select> options or value (e.g., POS Quick Add Customer)
    const observer = new MutationObserver(() => {
      syncInputFromSelect();
    });
    observer.observe(select, { childList: true, attributes: true, subtree: true });
    select.addEventListener("change", syncInputFromSelect);

    // Prevent label click from jumping to hidden select
    if (select.id) {
      document.querySelectorAll(`label[for="${select.id}"]`).forEach((lbl) => {
        lbl.addEventListener("click", (e) => {
          e.preventDefault();
          input.focus();
        });
      });
    }

    // Keep native required select UX friendly by focusing the visible search box if invalid
    if (isRequired) {
      select.addEventListener("invalid", (e) => {
        e.preventDefault();
        input.focus();
        renderOptions(input.value);
      });
    }

    syncInputFromSelect();
  }

  function initAll(root) {
    (root || document).querySelectorAll(SELECTOR).forEach(enhanceSelect);
  }

  window.msInitSearchableSelects = initAll;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initAll(document));
  } else {
    initAll(document);
  }

  document.body?.addEventListener?.("htmx:afterSwap", (e) => {
    if (e.target) initAll(e.target);
  });
})();
