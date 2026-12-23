/* Zero-dependency searchable dropdown enhancer for the entire MARINA SHOES ERP.
 * - Uses a body-level `position: fixed` listbox so it is NEVER clipped by overflow-x-auto tables.
 * - Automatically enhances Customer, Invoice, Product/Variant, Supplier, PO, and GRN selects,
 *   plus any large <select> (8+ options) unless marked with data-no-search="1".
 * - Preserves the native <select> in the DOM for normal form submit, required validation, and JS listeners.
 */
(function () {
  "use strict";

  const ALWAYS_NAMES = new Set([
    "customer",
    "invoice",
    "variant",
    "supplier",
    "purchase_order",
    "goods_receipt",
  ]);

  function shouldEnhance(select) {
    if (!select || select.dataset.msSearchReady === "1") return false;
    if (select.dataset.noSearch === "1" || select.multiple) return false;
    if (select.dataset.searchable === "1") return true;
    const rawName = (select.getAttribute("name") || "").toLowerCase();
    // Skip Django empty_form template rows (enhanced after cloning in line_items.js)
    if (rawName.includes("__prefix__")) return false;
    const baseName = rawName.split("-").pop();
    if (ALWAYS_NAMES.has(rawName) || ALWAYS_NAMES.has(baseName)) return true;
    // Skip tiny control toggles like print format / status filters
    if (rawName.includes("print_format") || rawName.includes("print-format")) return false;
    return select.options.length >= 8;
  }

  function placeholderFor(select) {
    if (select.dataset.searchPlaceholder) return select.dataset.searchPlaceholder;
    const base = (select.getAttribute("name") || "").toLowerCase().split("-").pop();
    if (base === "customer") return "Search customer name, code, phone...";
    if (base === "invoice") return "Search invoice # or customer...";
    if (base === "variant") return "Search product, model #, SKU...";
    if (base === "supplier") return "Search supplier name or phone...";
    if (base === "purchase_order") return "Search PO #...";
    if (base === "goods_receipt") return "Search GRN # or supplier...";
    return "Type to search...";
  }

  function enhanceSelect(select) {
    if (!shouldEnhance(select)) return;
    select.dataset.msSearchReady = "1";

    const isRequired = select.hasAttribute("required");
    const placeholder = placeholderFor(select);
    const isRtl = document.documentElement.getAttribute("dir") === "rtl";

    const wrap = document.createElement("div");
    wrap.className = "ms-ss-wrap relative w-full";
    wrap.style.minWidth = "180px";
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);

    // Keep native select in DOM for submit/validation/change events, hidden cleanly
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

    const searchIcon = document.createElement("span");
    searchIcon.setAttribute("aria-hidden", "true");
    searchIcon.innerHTML =
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>';
    searchIcon.className =
      "pointer-events-none text-slate-400 absolute top-1/2 -translate-y-1/2 " +
      (isRtl ? "right-2.5" : "left-2.5");

    const input = document.createElement("input");
    input.type = "text";
    input.autocomplete = "off";
    input.placeholder = placeholder;
    input.className = "ms-ss-input";
    input.style.paddingLeft = isRtl ? "3rem" : "2rem";
    input.style.paddingRight = isRtl ? "2rem" : "3rem";
    input.style.width = "100%";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.title = "Clear selection";
    clearBtn.setAttribute("aria-label", "Clear selection");
    clearBtn.textContent = "×";
    clearBtn.className =
      "ms-ss-clear hidden absolute top-1/2 -translate-y-1/2 px-1 text-slate-400 hover:text-rose-600 font-bold text-base leading-none cursor-pointer " +
      (isRtl ? "left-6" : "right-6");

    const arrow = document.createElement("span");
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "▾";
    arrow.className =
      "ms-ss-arrow absolute top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none text-xs " +
      (isRtl ? "left-2.5" : "right-2.5");

    inputRow.appendChild(searchIcon);
    inputRow.appendChild(input);
    inputRow.appendChild(clearBtn);
    inputRow.appendChild(arrow);
    wrap.appendChild(inputRow);

    // Body-level portal listbox so overflow-x-auto tables NEVER clip results
    const list = document.createElement("div");
    list.setAttribute("role", "listbox");
    list.className = "ms-ss-list hidden bg-white border border-slate-300 rounded-lg shadow-xl text-sm";
    list.style.position = "fixed";
    list.style.zIndex = "9999";
    list.style.maxHeight = "260px";
    list.style.overflowY = "auto";
    list.style.boxShadow = "0 12px 28px rgba(15, 23, 42, 0.18)";
    document.body.appendChild(list);

    let activeIndex = -1;
    let visibleItems = [];
    let isOpen = false;
    let blurTimer = null;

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

    function positionList() {
      if (!isOpen) return;
      const rect = input.getBoundingClientRect();
      const vw = window.innerWidth || document.documentElement.clientWidth;
      const vh = window.innerHeight || document.documentElement.clientHeight;
      const width = Math.min(Math.max(rect.width, 260), vw - 16);
      let left = isRtl ? rect.right - width : rect.left;
      left = Math.max(8, Math.min(left, vw - width - 8));
      const spaceBelow = vh - rect.bottom - 8;
      const spaceAbove = rect.top - 8;
      list.style.width = width + "px";
      list.style.left = left + "px";
      if (spaceBelow < 180 && spaceAbove > spaceBelow) {
        list.style.maxHeight = Math.min(260, spaceAbove) + "px";
        list.style.top = "auto";
        list.style.bottom = vh - rect.top + 4 + "px";
      } else {
        list.style.maxHeight = Math.min(260, Math.max(spaceBelow, 120)) + "px";
        list.style.bottom = "auto";
        list.style.top = rect.bottom + 4 + "px";
      }
    }

    function closeList() {
      isOpen = false;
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
      const tokens = q ? q.split(/\s+/).filter(Boolean) : [];
      list.innerHTML = "";
      visibleItems = [];
      activeIndex = -1;

      const options = Array.from(select.options);
      const matches = options.filter((opt) => {
        if (opt.value === "") return tokens.length === 0 && !isRequired;
        if (tokens.length === 0) return true;
        const hay = opt.textContent.toLowerCase();
        return tokens.every((tok) => hay.includes(tok) || opt.value.toLowerCase() === tok);
      });

      if (matches.length === 0) {
        const empty = document.createElement("div");
        empty.className = "px-3 py-3 text-slate-500 text-xs text-center";
        empty.textContent = "No matching records found";
        list.appendChild(empty);
      } else {
        matches.slice(0, 200).forEach((opt) => {
          const item = document.createElement("button");
          item.type = "button";
          item.setAttribute("role", "option");
          const isCurrent = opt.value === select.value && opt.value !== "";
          item.className =
            "w-full text-left px-3 py-2 border-b border-slate-100 last:border-b-0 hover:bg-sky-50 transition cursor-pointer " +
            (opt.value === "" ? "text-slate-400 italic " : "text-slate-800 ") +
            (isCurrent ? "bg-sky-50 font-semibold " : "");
          if (isRtl) item.style.textAlign = "right";
          item.textContent = opt.value === "" ? opt.textContent.trim() || "— None —" : opt.textContent.trim();
          item.addEventListener("mousedown", (e) => {
            e.preventDefault();
            clearTimeout(blurTimer);
            selectOption(opt);
          });
          list.appendChild(item);
          visibleItems.push(item);
        });
        if (matches.length > 200) {
          const note = document.createElement("div");
          note.className = "px-3 py-2 text-slate-400 text-[11px] text-center bg-slate-50";
          note.textContent = `Showing first 200 of ${matches.length} — type more to narrow results`;
          list.appendChild(note);
        }
      }

      isOpen = true;
      list.classList.remove("hidden");
      input.setAttribute("aria-expanded", "true");
      positionList();
    }

    input.addEventListener("focus", () => {
      clearTimeout(blurTimer);
      renderOptions("");
      input.select();
    });

    input.addEventListener("click", () => {
      if (!isOpen) {
        renderOptions("");
        input.select();
      }
    });

    input.addEventListener("input", () => {
      renderOptions(input.value);
      clearBtn.classList.toggle("hidden", input.value === "" && select.value === "");
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (!isOpen) renderOptions(input.value);
        if (visibleItems.length) highlightItem(Math.min(activeIndex + 1, visibleItems.length - 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (visibleItems.length) highlightItem(Math.max(activeIndex - 1, 0));
      } else if (e.key === "Enter") {
        if (isOpen) {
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
      blurTimer = setTimeout(() => {
        closeList();
        syncInputFromSelect();
      }, 160);
    });

    clearBtn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      clearTimeout(blurTimer);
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

    window.addEventListener("scroll", positionList, true);
    window.addEventListener("resize", positionList);

    const observer = new MutationObserver(() => {
      syncInputFromSelect();
    });
    observer.observe(select, { childList: true, attributes: true, subtree: true });
    select.addEventListener("change", syncInputFromSelect);

    if (select.id) {
      document.querySelectorAll(`label[for="${select.id}"]`).forEach((lbl) => {
        lbl.addEventListener("click", (e) => {
          e.preventDefault();
          input.focus();
        });
      });
    }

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
    (root || document).querySelectorAll("select").forEach(enhanceSelect);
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
