let posActiveRowId = null;
let posPendingEnterQuery = null;

function posEscapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function posSetActiveRow(rowEl) {
  document.querySelectorAll("#pos-cart-body tr").forEach((tr) => {
    tr.classList.remove("bg-sky-50");
  });
  if (rowEl) {
    rowEl.classList.add("bg-sky-50");
    posActiveRowId = rowEl.id;
  } else {
    posActiveRowId = null;
  }
}

function posGetActiveRow() {
  if (posActiveRowId) {
    const el = document.getElementById(posActiveRowId);
    if (el) return el;
  }
  const rows = document.querySelectorAll("#pos-cart-body tr");
  return rows.length ? rows[rows.length - 1] : null;
}

const PAIRS_PER_DOZEN = 12;

function posAddItem(variantId, sku, label, availDozens, availPairs, unitsPerCarton, wholesalePrice, modelNo, purchaseUom, availCartons) {
  const body = document.getElementById("pos-cart-body");
  const existing = document.getElementById(`pos-row-${variantId}`);
  const maxDoz = Math.max(parseInt(availDozens || "0", 10), 0);
  const pairsAvail = parseInt(availPairs || "0", 10);
  const ctnAvail = Math.max(parseInt(availCartons || "0", 10), 0);
  const ppc = Math.max(parseInt(unitsPerCarton || "24", 10), 1);
  if (existing) {
    const qtyInput = existing.querySelector('input[name="qty"]');
    qtyInput.value = parseInt(qtyInput.value || "1", 10) + 1;
    posSetActiveRow(existing);
    posRecalc();
    return;
  }
  const canEditPrice = document.getElementById("pos-form")?.dataset.canEditPrice === "1";
  const stockLabel = document.getElementById("pos-form")?.dataset.labelStock || "Available";
  const readonlyAttr = canEditPrice ? "" : "readonly";
  const modelText = modelNo ? ` [${posEscapeHtml(modelNo)}]` : "";
  const dpc = ppc % PAIRS_PER_DOZEN === 0 ? ppc / PAIRS_PER_DOZEN : Number((ppc / PAIRS_PER_DOZEN).toFixed(2));
  const uomText = ` &middot; ${dpc} Dozen Carton (1 Doz = ${PAIRS_PER_DOZEN} Pairs)`;
  const tr = document.createElement("tr");
  tr.id = `pos-row-${variantId}`;
  tr.dataset.availDozens = String(maxDoz);
  tr.dataset.availPairs = String(pairsAvail);
  tr.dataset.availCartons = String(ctnAvail);
  tr.dataset.unitsPerCarton = String(ppc);
  tr.className = "border-b border-slate-100 cursor-pointer";
  tr.addEventListener("click", () => posSetActiveRow(tr));
  tr.innerHTML = `
    <td class="p-2 text-xs">
      <input type="hidden" name="variant_id" value="${posEscapeHtml(variantId)}" />
      <div class="font-semibold text-slate-900">${posEscapeHtml(label)}${modelText}</div>
      <div class="font-mono text-slate-400">${posEscapeHtml(sku)}${uomText}</div>
      <div class="text-[11px] font-semibold ${pairsAvail <= 0 ? 'text-rose-600' : 'text-emerald-700'} pos-stock-hint">${posEscapeHtml(stockLabel)}: ${ctnAvail} Ctn &middot; ${maxDoz} Dozen (${pairsAvail} Pairs)</div>
    </td>
    <td class="p-2 w-20"><input type="number" name="qty" min="1" value="1" onfocus="posSetActiveRow(this.closest('tr'))" oninput="posRecalc()" /></td>
    <td class="p-2 text-right font-mono text-xs text-slate-700 font-semibold pos-pairs-cell">${PAIRS_PER_DOZEN}</td>
    <td class="p-2 w-28"><input type="number" step="0.001" min="0" name="unit_price" value="${posEscapeHtml(wholesalePrice)}" ${readonlyAttr} onfocus="posSetActiveRow(this.closest('tr'))" oninput="posRecalc()" /></td>
    <td class="p-2 w-20"><input type="number" step="0.01" min="0" max="100" name="discount_percent" value="0" onfocus="posSetActiveRow(this.closest('tr'))" oninput="posRecalc()" /></td>
    <td class="p-2 text-right font-semibold pos-line-total">${posEscapeHtml(wholesalePrice)}</td>
    <td class="p-2 text-right"><button type="button" onclick="event.stopPropagation(); posRemoveRow(this.closest('tr'));" class="text-rose-600 font-bold text-xs">✕</button></td>
  `;
  body.appendChild(tr);
  posSetActiveRow(tr);
  posRecalc();
}

function posRemoveRow(tr) {
  if (!tr) return;
  const wasActive = tr.id === posActiveRowId;
  tr.remove();
  if (wasActive) {
    posSetActiveRow(posGetActiveRow());
  }
  posRecalc();
}

function posAdjustActiveQty(delta) {
  const row = posGetActiveRow();
  if (!row) return;
  const qtyInput = row.querySelector('input[name="qty"]');
  if (!qtyInput) return;
  const nextVal = Math.max(1, parseInt(qtyInput.value || "1", 10) + delta);
  qtyInput.value = nextVal;
  posSetActiveRow(row);
  posRecalc();
}

function posResetBill() {
  const body = document.getElementById("pos-cart-body");
  if (body) body.innerHTML = "";
  posActiveRowId = null;
  const disc = document.getElementById("pos-inv-disc");
  if (disc) disc.value = "0.000";
  const paid = document.getElementById("pos-amount-paid");
  if (paid) paid.value = "0.000";
  const ref = document.querySelector('#pos-form input[name="payment_reference"]');
  if (ref) ref.value = "";
  const search = document.getElementById("pos-search-input");
  if (search) {
    search.value = "";
    search.dispatchEvent(new Event("search", { bubbles: true }));
    search.focus();
  }
  posRecalc();
}

function posTryQuickAddMatch(query) {
  const results = Array.from(document.querySelectorAll("#pos-search-results .pos-result-item"));
  if (!results.length) return false;
  const qLower = (query || "").trim().toLowerCase();
  let match = null;
  if (qLower) {
    match = results.find(
      (btn) =>
        (btn.dataset.barcode || "").trim().toLowerCase() === qLower ||
        (btn.dataset.sku || "").trim().toLowerCase() === qLower
    );
  }
  if (!match && results.length === 1) {
    match = results[0];
  }
  if (!match && qLower) {
    match = results[0];
  }
  if (!match) return false;
  match.click();
  const search = document.getElementById("pos-search-input");
  if (search) {
    search.value = "";
    search.focus();
    if (window.htmx) {
      const url = search.getAttribute("hx-get");
      if (url) window.htmx.ajax("GET", url, { target: "#pos-search-results" });
    }
  }
  return true;
}

function posSyncInvoiceType() {
  const typeEl = document.getElementById("pos-invoice-type");
  const paidEl = document.getElementById("pos-amount-paid");
  const totalEl = document.getElementById("pos-est-total");
  if (!typeEl || !paidEl || !totalEl) return;
  if (typeEl.value === "CASH") {
    paidEl.value = totalEl.textContent || "0.000";
  } else {
    paidEl.value = "0.000";
  }
  posUpdateBalance();
}

function posUpdateBalance() {
  const total = parseFloat(document.getElementById("pos-est-total")?.textContent || "0");
  const paid = parseFloat(document.getElementById("pos-amount-paid")?.value || "0");
  const balEl = document.getElementById("pos-balance-due");
  if (balEl) balEl.textContent = Math.max(total - paid, 0).toFixed(3);
}

function posRecalc() {
  let total = 0;
  let sumDozens = 0;
  let sumPairs = 0;
  let sumCartons = 0;
  document.querySelectorAll("#pos-cart-body tr").forEach((tr) => {
    const qtyInput = tr.querySelector('input[name="qty"]');
    const qty = parseFloat(qtyInput?.value || "0");
    const reqPairs = Math.round(qty) * PAIRS_PER_DOZEN;
    const ppc = Math.max(parseInt(tr.dataset.unitsPerCarton || "24", 10), 1);
    sumDozens += Math.round(qty);
    sumPairs += reqPairs;
    sumCartons += reqPairs / ppc;
    const availPairs = parseInt(tr.dataset.availPairs || "0", 10);
    const pairsCell = tr.querySelector(".pos-pairs-cell");
    if (pairsCell) pairsCell.textContent = String(reqPairs);
    const stockHint = tr.querySelector(".pos-stock-hint");
    if (stockHint) {
      const stockLabel = document.getElementById("pos-form")?.dataset.labelStock || "Available";
      const availDoz = Math.max(parseInt(tr.dataset.availDozens || "0", 10), 0);
      if (reqPairs > availPairs) {
        stockHint.textContent = `Insufficient stock! ${stockLabel}: ${availDoz} Dozen (${availPairs} Pairs), Requested: ${Math.round(qty)} Dozen (${reqPairs} Pairs)`;
        stockHint.className = "text-[11px] font-bold text-rose-600 pos-stock-hint";
        qtyInput?.classList.add("border-rose-500", "bg-rose-50");
      } else {
        const remPairs = availPairs - reqPairs;
        const remDoz = Math.floor(remPairs / PAIRS_PER_DOZEN);
        stockHint.textContent = `${stockLabel}: ${availDoz} Dozen (${availPairs} Pairs) → After sale: ${remDoz} Dozen (${remPairs} Pairs)`;
        stockHint.className = "text-[11px] font-semibold text-emerald-700 pos-stock-hint";
        qtyInput?.classList.remove("border-rose-500", "bg-rose-50");
      }
    }
    const price = parseFloat(tr.querySelector('input[name="unit_price"]')?.value || "0");
    const discPct = parseFloat(tr.querySelector('input[name="discount_percent"]')?.value || "0");
    const net = qty * price * (1 - discPct / 100);
    tr.querySelector(".pos-line-total").textContent = net.toFixed(3);
    total += net;
  });
  const invDisc = parseFloat(document.getElementById("pos-inv-disc")?.value || "0");
  const totCtnEl = document.getElementById("pos-total-cartons");
  if (totCtnEl) {
    const ctnStr = Number.isInteger(sumCartons) ? String(sumCartons) : sumCartons.toFixed(2).replace(/\.?0+$/, "");
    totCtnEl.textContent = `${ctnStr} Ctn`;
  }
  const totDozEl = document.getElementById("pos-total-dozens");
  if (totDozEl) totDozEl.textContent = `${sumDozens} Dozen`;
  const totPrsEl = document.getElementById("pos-total-pairs");
  if (totPrsEl) totPrsEl.textContent = `${sumPairs} Pairs`;
  const finalNet = Math.max(total - invDisc, 0);
  const el = document.getElementById("pos-est-total");
  if (el) el.textContent = finalNet.toFixed(3);
  const typeEl = document.getElementById("pos-invoice-type");
  const paidEl = document.getElementById("pos-amount-paid");
  if (typeEl && paidEl && typeEl.value === "CASH") {
    paidEl.value = finalNet.toFixed(3);
  }
  posUpdateBalance();
}

function posHandleSubmit(form) {
  const rows = document.querySelectorAll("#pos-cart-body tr");
  if (rows.length === 0) {
    alert(form.dataset.msgEmpty || "Please add at least one wholesale product to the bill.");
    return false;
  }
  const printAfter = document.getElementById("pos-print-after-save")?.value === "1";
  const btn = document.getElementById("pos-submit-btn");
  if (btn) {
    btn.disabled = true;
    if (!printAfter) btn.textContent = form.dataset.msgProcessing || "Issuing Invoice...";
  }
  const printBtn = document.getElementById("pos-submit-print-btn");
  if (printBtn) {
    printBtn.disabled = true;
    if (printAfter) printBtn.textContent = form.dataset.msgProcessing || "Issuing Invoice...";
  }
  return true;
}

function posOpenCustomerModal() {
  const modal = document.getElementById("pos-customer-modal");
  if (modal) modal.classList.remove("hidden");
}

function posCloseCustomerModal() {
  const modal = document.getElementById("pos-customer-modal");
  if (modal) modal.classList.add("hidden");
}

async function posQuickAddCustomer(form) {
  const errEl = document.getElementById("pos-quick-customer-err");
  if (errEl) errEl.classList.add("hidden");
  try {
    const resp = await fetch(form.dataset.url, {
      method: "POST",
      body: new FormData(form),
    });
    const data = await resp.json();
    if (!resp.ok) {
      if (errEl) {
        errEl.textContent = data.error || "Unable to add customer.";
        errEl.classList.remove("hidden");
      }
      return false;
    }
    const sel = document.getElementById("pos-customer-select");
    if (sel) {
      const opt = document.createElement("option");
      opt.value = data.id;
      opt.textContent = `${data.name} (${data.phone})`;
      opt.selected = true;
      sel.appendChild(opt);
    }
    form.reset();
    posCloseCustomerModal();
  } catch (e) {
    if (errEl) {
      errEl.textContent = "Network error adding customer.";
      errEl.classList.remove("hidden");
    }
  }
  return false;
}

document.addEventListener("DOMContentLoaded", () => {
  posSyncInvoiceType();

  const fmtSel = document.getElementById("pos-print-format");
  if (fmtSel) {
    try {
      const saved = localStorage.getItem("ms_print_format");
      if (saved === "80mm" || saved === "a4") fmtSel.value = saved;
    } catch (e) {}
    fmtSel.addEventListener("change", () => {
      try { localStorage.setItem("ms_print_format", fmtSel.value); } catch (e) {}
    });
  }

  const searchInput = document.getElementById("pos-search-input");
  const resultsEl = document.getElementById("pos-search-results");
  if (searchInput && resultsEl) {
    searchInput.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const q = searchInput.value.trim();
      if (!q) return;
      const exactInDom = Array.from(resultsEl.querySelectorAll(".pos-result-item")).find(
        (btn) =>
          (btn.dataset.barcode || "").trim().toLowerCase() === q.toLowerCase() ||
          (btn.dataset.sku || "").trim().toLowerCase() === q.toLowerCase()
      );
      if (exactInDom) {
        posTryQuickAddMatch(q);
      } else if (window.htmx) {
        posPendingEnterQuery = q;
        const url = searchInput.getAttribute("hx-get");
        if (url) {
          window.htmx.ajax("GET", `${url}?q=${encodeURIComponent(q)}`, { target: "#pos-search-results" });
        }
      } else {
        posTryQuickAddMatch(q);
      }
    });

    document.body.addEventListener("htmx:afterSwap", (e) => {
      if (e.target && e.target.id === "pos-search-results" && posPendingEnterQuery) {
        const q = posPendingEnterQuery;
        posPendingEnterQuery = null;
        posTryQuickAddMatch(q);
      }
    });
  }

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

    if (e.key === "F9") {
      const form = document.getElementById("pos-form");
      if (form) {
        e.preventDefault();
        const flag = document.getElementById("pos-print-after-save");
        if (flag) flag.value = "1";
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else if (posHandleSubmit(form)) form.submit();
      }
      return;
    }

    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      const form = document.getElementById("pos-form");
      if (form) {
        e.preventDefault();
        const flag = document.getElementById("pos-print-after-save");
        if (flag) flag.value = "0";
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else if (posHandleSubmit(form)) form.submit();
      }
      return;
    }

    if (e.altKey && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      posResetBill();
      return;
    }

    if (inInput) return;

    if (e.key === "/") {
      const si = document.getElementById("pos-search-input");
      if (si) {
        e.preventDefault();
        si.focus();
        si.select();
      }
    } else if (e.key === "+" || e.key === "=") {
      e.preventDefault();
      posAdjustActiveQty(1);
    } else if (e.key === "-" || e.key === "_") {
      e.preventDefault();
      posAdjustActiveQty(-1);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      const row = posGetActiveRow();
      if (row) {
        e.preventDefault();
        posRemoveRow(row);
      }
    }
  });
});
