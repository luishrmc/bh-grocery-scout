/**
 * Live Click & Collect search and watchlist pinning panel (S1C-1).
 */

import { pinWatchlistSku, searchProducts } from "./api.js";
import {
    escapeHtml,
    formatBrl,
    formatUnitPrice,
    getState,
    normalizeCep,
    refreshIcons,
    renderShelfBadge,
    safeHttpUrl,
    setState,
} from "./state.js";

let onPinnedCallback = async () => {};
let onSearchedCallback = async () => {};
let showToastCallback = () => {};
let activeSearchController = null;
let activeSearchSeq = 0;

export function abortActiveSearch() {
    if (activeSearchController) {
        activeSearchController.abort();
        activeSearchController = null;
    }
}

export function initSearch({ onPinned, onSearched, showToast } = {}) {
    onPinnedCallback = onPinned || (async () => {});
    onSearchedCallback = onSearched || (async () => {});
    showToastCallback = showToast || (() => {});

    const form = document.getElementById("search-form");
    const queryInput = document.getElementById("search-query");
    const inStoreToggle = document.getElementById("search-in-store-only");
    const pillsEl = document.getElementById("search-store-pills");
    const resultsEl = document.getElementById("search-results");

    if (form) {
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const q = queryInput ? queryInput.value.trim() : "";
            if (!q) {
                showToastCallback("Enter a product query to search.", "warn");
                return;
            }
            await runSearch(q);
        });
    }

    if (inStoreToggle) {
        inStoreToggle.addEventListener("change", async () => {
            abortActiveSearch();
            setState((s) => {
                s.search.inStoreOnly = Boolean(inStoreToggle.checked);
            });
            const q = getState().search.query || (queryInput ? queryInput.value.trim() : "");
            if (q) {
                await runSearch(q);
            }
        });
    }

    if (pillsEl) {
        pillsEl.addEventListener("click", async (event) => {
            const resetBtn = event.target.closest("button[data-store-reset]");
            if (resetBtn) {
                abortActiveSearch();
                setState((s) => {
                    s.search.selectedStores = [];
                });
                renderStorePills();
                const q = getState().search.query;
                if (q) {
                    await runSearch(q);
                }
                return;
            }
            const btn = event.target.closest("button[data-store-slug]");
            if (!btn) return;
            abortActiveSearch();
            const slug = btn.dataset.storeSlug;
            setState((s) => {
                const current = new Set(s.search.selectedStores);
                if (current.has(slug)) {
                    current.delete(slug);
                } else {
                    current.add(slug);
                }
                s.search.selectedStores = Array.from(current);
            });
            renderStorePills();
            const q = getState().search.query;
            if (q) {
                await runSearch(q);
            }
        });
    }

    if (resultsEl) {
        resultsEl.addEventListener("click", async (event) => {
            const pinBtn = event.target.closest("button[data-pin-index]");
            if (!pinBtn) return;
            const idx = Number(pinBtn.dataset.pinIndex);
            const item = getState().search.results[idx];
            if (!item) return;

            const card = pinBtn.closest("[data-search-card]");
            const targetSelect = card ? card.querySelector("select[data-pin-target]") : null;
            const selectedProductId = targetSelect && targetSelect.value ? Number(targetSelect.value) : null;

            pinBtn.disabled = true;
            const originalHtml = pinBtn.innerHTML;
            pinBtn.textContent = "Pinning...";

            try {
                const payload = {
                    product_id: selectedProductId,
                    name: selectedProductId ? null : item.title,
                    target_query: selectedProductId ? null : getState().search.query || item.title,
                    unit_type: item.unit_type || null,
                    sku: {
                        store_slug: item.store_slug,
                        sku_id: item.sku_id,
                        title: item.title,
                        seller_id: item.seller_id || "1",
                        public_url: item.public_url || null,
                        measurement_unit: item.measurement_unit || null,
                        unit_multiplier: item.unit_multiplier || 1.0,
                        in_stock: item.in_stock,
                        price: item.price,
                        list_price: item.list_price,
                        unit_price: item.unit_price,
                        unit_type: item.unit_type,
                        wholesale_price: item.wholesale_price,
                        wholesale_min_qty: item.wholesale_min_qty,
                        shipping_estimate: item.shipping_estimate,
                        in_store_now: item.in_store_now,
                        scraped_date: item.scraped_date,
                    },
                };
                const saved = await pinWatchlistSku(payload);
                showToastCallback(`Pinned "${saved.name}" (${item.store_name}) to watchlist.`, "ok");
                await onPinnedCallback(saved);
            } catch (err) {
                showToastCallback(`Pin failed: ${err.message}`, "error");
                pinBtn.disabled = false;
                pinBtn.innerHTML = originalHtml;
            }
        });
    }
}

export function renderStorePills() {
    const pillsEl = document.getElementById("search-store-pills");
    if (!pillsEl) return;
    const { stores, search } = getState();
    const selected = new Set(search.selectedStores);

    const resetPill =
        selected.size > 0
            ? '<button type="button" class="scout-pill" data-store-reset="true" aria-pressed="false">All Stores</button>'
            : "";

    const storePills = stores
        .map((store) => {
            const active = selected.has(store.slug);
            return `<button type="button" class="scout-pill" data-store-slug="${escapeHtml(store.slug)}" aria-pressed="${active ? "true" : "false"}">${escapeHtml(store.name)}</button>`;
        })
        .join("");

    pillsEl.innerHTML = `${resetPill}${storePills}`;
}

export async function runSearch(query) {
    abortActiveSearch();
    const controller = new AbortController();
    activeSearchController = controller;
    const requestSeq = ++activeSearchSeq;

    const cepInput = document.getElementById("cep-input");
    const cep = normalizeCep(cepInput ? cepInput.value : getState().cep) || "31270110";

    setState((s) => {
        s.cep = cep;
        s.search.cep = cep;
        s.search.query = query;
        s.search.loading = true;
        s.search.error = null;
    });

    renderSearchResults();

    try {
        const data = await searchProducts(
            {
                q: query,
                cep,
                stores: getState().search.selectedStores,
                limit: 12,
                inStoreOnly: getState().search.inStoreOnly,
            },
            { signal: controller.signal }
        );
        if (controller.signal.aborted || requestSeq !== activeSearchSeq) {
            return;
        }
        setState((s) => {
            s.search.loading = false;
            s.search.cep = data.cep || cep;
            s.search.results = data.results || [];
            s.search.storeErrors = data.store_errors || [];
            s.search.total = data.total ?? (data.results ? data.results.length : 0);
        });
        await onSearchedCallback(data);
    } catch (err) {
        const isAbort = err?.name === "AbortError" || controller.signal.aborted;
        if (isAbort) {
            if (requestSeq === activeSearchSeq) {
                setState((s) => {
                    s.search.loading = false;
                    s.search.error = null;
                });
            }
            return;
        }
        if (requestSeq === activeSearchSeq) {
            setState((s) => {
                s.search.loading = false;
                s.search.error = err.message;
                s.search.results = [];
                s.search.storeErrors = [];
                s.search.total = 0;
            });
        }
    } finally {
        if (activeSearchController === controller) {
            activeSearchController = null;
        }
        if (requestSeq === activeSearchSeq) {
            renderSearchResults();
        }
    }
}

export function renderSearchResults() {
    const resultsEl = document.getElementById("search-results");
    const metaEl = document.getElementById("search-meta");
    const errorsEl = document.getElementById("search-errors");
    if (!resultsEl || !metaEl || !errorsEl) return;

    const { cep, search, compare } = getState();
    const activeCep = search.cep || cep || "31270110";

    if (search.storeErrors.length > 0) {
        errorsEl.classList.remove("hidden");
        errorsEl.innerHTML = search.storeErrors
            .map(
                (err) =>
                    `<div class="rounded border border-amber-500/30 bg-amber-500/10 px-3 py-1.5">Store <strong>${escapeHtml(err.store_slug)}</strong> warning: ${escapeHtml(err.error)}</div>`
            )
            .join("");
    } else {
        errorsEl.classList.add("hidden");
        errorsEl.innerHTML = "";
    }

    if (search.loading) {
        metaEl.classList.remove("hidden");
        metaEl.textContent = `Searching Click & Collect inventory for "${search.query}" (CEP ${activeCep})...`;
        resultsEl.innerHTML = "";
        return;
    }

    if (search.error) {
        metaEl.classList.remove("hidden");
        metaEl.textContent = `Search failed: ${search.error}`;
        resultsEl.innerHTML = "";
        return;
    }

    if (!search.query) {
        metaEl.classList.add("hidden");
        resultsEl.innerHTML = "";
        return;
    }

    metaEl.classList.remove("hidden");
    metaEl.textContent = `${search.total} result(s) for "${search.query}" · CEP ${activeCep}${search.inStoreOnly ? " · In-Store Only" : ""}`;

    if (search.results.length === 0) {
        resultsEl.innerHTML =
            '<div class="col-span-full rounded-lg border border-slate-800 bg-slate-900/50 p-4 text-center text-xs text-slate-400">No matching pickup offers found for this query/filter.</div>';
        return;
    }

    const productOptions = (compare.products || [])
        .map((p) => `<option value="${Number(p.product_id)}">Attach to: ${escapeHtml(p.name)}</option>`)
        .join("");

    resultsEl.innerHTML = search.results
        .map((item, index) => {
            const href = safeHttpUrl(item.public_url);
            const titleHtml = href
                ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" class="font-medium text-slate-100 hover:text-emerald-400 hover:underline">${escapeHtml(item.title)}</a>`
                : `<span class="font-medium text-slate-100">${escapeHtml(item.title)}</span>`;

            const listPriceHtml =
                item.list_price !== null &&
                item.price !== null &&
                Number(item.list_price) > Number(item.price)
                    ? `<span class="tabular-nums text-xs text-slate-500 line-through">${formatBrl(item.list_price)}</span>`
                    : "";

            const wholesaleHtml =
                item.wholesale_price !== null && item.wholesale_min_qty
                    ? `<div><span class="scout-badge scout-badge-wholesale tabular-nums">Bulk ${Number(item.wholesale_min_qty)}+ ${formatBrl(item.wholesale_price)}</span></div>`
                    : "";

            return `
                <article data-search-card class="scout-card min-w-0 flex flex-col justify-between gap-3 p-3.5">
                    <div class="min-w-0 space-y-2">
                        <div class="flex items-start justify-between gap-2">
                            <span class="text-xs font-semibold uppercase tracking-wide text-emerald-400">${escapeHtml(item.store_name)}</span>
                            ${renderShelfBadge(item)}
                        </div>
                        <div class="text-sm leading-snug">${titleHtml}</div>
                        <div class="min-w-0 truncate text-[11px] text-slate-400" title="${escapeHtml(item.pickup_branch_name ? `${item.pickup_branch_name} · SKU ${item.sku_id}` : `SKU ${item.sku_id}`)}">
                            ${item.pickup_branch_name ? `Pickup: ${escapeHtml(item.pickup_branch_name)} · ` : ""}SKU ${escapeHtml(item.sku_id)}
                        </div>
                    </div>

                    <div class="space-y-2.5 border-t border-slate-800 pt-2.5">
                        <div class="flex items-baseline justify-between gap-2">
                            <div class="flex items-baseline gap-2">
                                <span class="tabular-nums text-lg font-bold text-slate-50">${formatBrl(item.price)}</span>
                                ${listPriceHtml}
                            </div>
                            <span class="tabular-nums text-xs font-medium text-slate-300">${formatUnitPrice(item.unit_price, item.unit_type)}</span>
                        </div>
                        ${wholesaleHtml}

                        <div class="flex items-center gap-2">
                            <select data-pin-target autocomplete="off" class="scout-input min-w-0 flex-1 px-2 py-1 text-xs">
                                <option value="">+ New watchlist product</option>
                                ${productOptions}
                            </select>
                            <button
                                type="button"
                                data-pin-index="${index}"
                                class="scout-btn-secondary inline-flex shrink-0 items-center gap-1 px-2.5 py-1 text-xs font-medium text-emerald-300"
                            >
                                <i data-lucide="pin" class="h-3.5 w-3.5"></i>
                                <span>Pin</span>
                            </button>
                        </div>
                    </div>
                </article>
            `;
        })
        .join("");

    refreshIcons();
}
