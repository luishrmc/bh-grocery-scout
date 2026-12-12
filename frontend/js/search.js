/**
 * Live Click & Collect search, client-side sort/filter bar, and watchlist pinning panel (S1C-1 / S1C-5).
 */

import { pinWatchlistSku, searchProducts } from "./api.js";
import {
    AISLE_CATEGORIES,
    escapeHtml,
    formatBrl,
    formatUnitPrice,
    getState,
    normalizeCep,
    normalizeFilterText,
    refreshIcons,
    renderShelfBadge,
    safeHttpUrl,
    setState,
} from "./state.js";
import { attachSelectContainer, getSelectValue, mountSelect, renderSelectHtml } from "./ui-select.js";

export const SEARCH_SORT_OPTIONS = [
    { value: "in_store_first", label: "Sort: In-Store First" },
    { value: "unit_price_asc", label: "Sort: Unit Price (R$/kg, R$/L)" },
    { value: "price_asc", label: "Sort: Lowest Price (R$)" },
    { value: "wholesale_asc", label: "Sort: Wholesale Deal" },
    { value: "store_name_asc", label: "Sort: Store Name (A-Z)" },
];

let onPinnedCallback = async () => {};
let onSearchedCallback = async () => {};
let showToastCallback = () => {};
let activeSearchController = null;
let activeSearchSeq = 0;

function cmpBoolDesc(a, b) {
    return (b ? 1 : 0) - (a ? 1 : 0);
}

function cmpNumAsc(a, b) {
    const aMissing = a === null || a === undefined || Number.isNaN(Number(a));
    const bMissing = b === null || b === undefined || Number.isNaN(Number(b));
    if (aMissing !== bMissing) {
        return aMissing ? 1 : -1;
    }
    if (aMissing && bMissing) {
        return 0;
    }
    return Number(a) - Number(b);
}

function cmpStoreName(a, b) {
    return String(a?.store_name || "").localeCompare(String(b?.store_name || ""), "pt-BR", {
        sensitivity: "base",
    });
}

function unitBucket(item) {
    if (item?.unit_price === null || item?.unit_price === undefined || Number.isNaN(Number(item.unit_price))) {
        return 2;
    }
    if (item.unit_type === "kg" || item.unit_type === "L") {
        return 0;
    }
    return 1;
}

function hasWholesaleDeal(item) {
    return item?.wholesale_price !== null && item?.wholesale_price !== undefined;
}

export function getVisibleSearchResults(
    results = getState().search.results,
    searchState = getState().search
) {
    const list = Array.isArray(results) ? results : [];
    const selectedStores = Array.isArray(searchState?.selectedStores) ? searchState.selectedStores : [];
    const selectedSet = selectedStores.length > 0 ? new Set(selectedStores) : null;
    const inStoreOnly = Boolean(searchState?.inStoreOnly);
    const wholesaleOnly = Boolean(searchState?.wholesaleOnly);
    const needle = normalizeFilterText(searchState?.textFilter || "");

    const filtered = list.filter((item) => {
        if (selectedSet && !selectedSet.has(item.store_slug)) {
            return false;
        }
        if (inStoreOnly && !(item.in_stock && item.in_store_now)) {
            return false;
        }
        if (wholesaleOnly && !hasWholesaleDeal(item)) {
            return false;
        }
        if (needle) {
            const haystack = normalizeFilterText(
                `${item.title || ""} ${item.brand || ""} ${item.store_name || ""} ${item.sku_id || ""}`
            );
            if (!haystack.includes(needle)) {
                return false;
            }
        }
        return true;
    });

    const sortBy = searchState?.sortBy || "in_store_first";
    return filtered.slice().sort((a, b) => {
        if (sortBy === "unit_price_asc") {
            return (
                cmpBoolDesc(a.in_stock, b.in_stock) ||
                unitBucket(a) - unitBucket(b) ||
                cmpNumAsc(a.unit_price, b.unit_price) ||
                cmpNumAsc(a.price, b.price) ||
                cmpStoreName(a, b)
            );
        }
        if (sortBy === "price_asc") {
            return (
                cmpBoolDesc(a.in_stock, b.in_stock) ||
                cmpNumAsc(a.price, b.price) ||
                cmpNumAsc(a.unit_price, b.unit_price) ||
                cmpStoreName(a, b)
            );
        }
        if (sortBy === "wholesale_asc") {
            const stockCmp = cmpBoolDesc(a.in_stock, b.in_stock);
            if (stockCmp !== 0) return stockCmp;
            const aW = hasWholesaleDeal(a);
            const bW = hasWholesaleDeal(b);
            if (aW !== bW) return aW ? -1 : 1;
            if (aW && bW) {
                return (
                    cmpNumAsc(a.wholesale_price, b.wholesale_price) ||
                    cmpNumAsc(a.price, b.price) ||
                    cmpStoreName(a, b)
                );
            }
            return cmpNumAsc(a.price, b.price) || cmpStoreName(a, b);
        }
        if (sortBy === "store_name_asc") {
            return (
                cmpStoreName(a, b) ||
                cmpBoolDesc(a.in_stock, b.in_stock) ||
                cmpNumAsc(a.unit_price, b.unit_price) ||
                cmpNumAsc(a.price, b.price)
            );
        }
        return (
            cmpBoolDesc(a.in_stock, b.in_stock) ||
            cmpBoolDesc(a.in_store_now, b.in_store_now) ||
            cmpNumAsc(a.unit_price, b.unit_price) ||
            cmpNumAsc(a.price, b.price) ||
            cmpStoreName(a, b)
        );
    });
}

function canFilterLocally(nextStores, nextInStoreOnly) {
    const { search, cep } = getState();
    const meta = search.lastFetchMeta;
    if (search.loading || !meta) {
        return false;
    }
    const cepInput = typeof document !== "undefined" ? document.getElementById("cep-input") : null;
    const inputCep = normalizeCep(cepInput ? cepInput.value : "");
    const activeCep = inputCep || search.cep || cep || "31270110";
    if (meta.query !== search.query || meta.cep !== activeCep) {
        return false;
    }
    const storesCovered =
        meta.fetchedAllStores ||
        (nextStores.length > 0 && nextStores.every((slug) => meta.fetchedStores.has(slug)));
    if (!storesCovered) {
        return false;
    }
    return !meta.fetchedInStoreOnly || Boolean(nextInStoreOnly);
}

export function abortActiveSearch() {
    if (activeSearchController) {
        activeSearchController.abort();
        activeSearchController = null;
    }
}

export function renderLinkingHint() {
    if (typeof document === "undefined") return;
    const hintEl = document.getElementById("search-linking-hint");
    if (!hintEl) return;

    const { groceryList } = getState();
    const linkingId = groceryList?.linkingItemId;
    if (!linkingId) {
        hintEl.classList.add("hidden");
        hintEl.innerHTML = "";
        return;
    }

    const item = (groceryList.items || []).find((entry) => Number(entry.id) === Number(linkingId));
    if (!item) {
        hintEl.classList.add("hidden");
        hintEl.innerHTML = "";
        return;
    }

    hintEl.classList.remove("hidden");
    hintEl.innerHTML = `
        <span class="text-emerald-200">Linking next pinned SKU to grocery item: <strong>${escapeHtml(item.name)}</strong></span>
        <button type="button" data-cancel-linking="true" class="scout-btn-secondary px-2 py-0.5 text-[11px]">Cancel</button>
    `;
}

export function initSearch({ onPinned, onSearched, showToast } = {}) {
    onPinnedCallback = onPinned || (async () => {});
    onSearchedCallback = onSearched || (async () => {});
    showToastCallback = showToast || (() => {});

    const form = document.getElementById("search-form");
    const queryInput = document.getElementById("search-query");
    const inStoreToggle = document.getElementById("search-in-store-only");
    const wholesaleToggle = document.getElementById("search-wholesale-only");
    const textFilterInput = document.getElementById("search-text-filter");
    const sortContainer = document.getElementById("search-sort-container");
    const linkingHintEl = document.getElementById("search-linking-hint");
    const pillsEl = document.getElementById("search-store-pills");
    const resultsEl = document.getElementById("search-results");

    if (sortContainer) {
        mountSelect(
            sortContainer,
            {
                id: "search-sort-select",
                name: "sort_by",
                value: getState().search.sortBy || "in_store_first",
                options: SEARCH_SORT_OPTIONS,
                ariaLabel: "Sort search results",
                compact: true,
            },
            ({ value }) => {
                setState((s) => {
                    s.search.sortBy = value || "in_store_first";
                });
                renderSearchResults();
            }
        );
    }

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
            const nextInStoreOnly = Boolean(inStoreToggle.checked);
            const currentStores = getState().search.selectedStores || [];
            if (canFilterLocally(currentStores, nextInStoreOnly)) {
                setState((s) => {
                    s.search.inStoreOnly = nextInStoreOnly;
                });
                renderSearchResults();
                return;
            }

            abortActiveSearch();
            setState((s) => {
                s.search.inStoreOnly = nextInStoreOnly;
            });
            const q = getState().search.query || (queryInput ? queryInput.value.trim() : "");
            if (q) {
                await runSearch(q);
            } else {
                renderSearchResults();
            }
        });
    }

    if (wholesaleToggle) {
        wholesaleToggle.addEventListener("change", () => {
            setState((s) => {
                s.search.wholesaleOnly = Boolean(wholesaleToggle.checked);
            });
            renderSearchResults();
        });
    }

    if (textFilterInput) {
        textFilterInput.addEventListener("input", () => {
            setState((s) => {
                s.search.textFilter = textFilterInput.value || "";
            });
            renderSearchResults();
        });
    }

    if (linkingHintEl) {
        linkingHintEl.addEventListener("click", (event) => {
            const cancelBtn = event.target?.closest?.("button[data-cancel-linking]");
            if (!cancelBtn) return;
            setState((s) => {
                s.groceryList.linkingItemId = null;
            });
            renderLinkingHint();
        });
    }

    if (pillsEl) {
        pillsEl.addEventListener("click", async (event) => {
            const resetBtn = event.target?.closest?.("button[data-store-reset]");
            if (resetBtn) {
                const currentInStoreOnly = Boolean(getState().search.inStoreOnly);
                if (canFilterLocally([], currentInStoreOnly)) {
                    setState((s) => {
                        s.search.selectedStores = [];
                    });
                    renderStorePills();
                    renderSearchResults();
                    return;
                }
                abortActiveSearch();
                setState((s) => {
                    s.search.selectedStores = [];
                });
                renderStorePills();
                const q = getState().search.query;
                if (q) {
                    await runSearch(q);
                } else {
                    renderSearchResults();
                }
                return;
            }
            const btn = event.target?.closest?.("button[data-store-slug]");
            if (!btn) return;

            const slug = btn.dataset.storeSlug;
            const currentSet = new Set(getState().search.selectedStores || []);
            if (currentSet.has(slug)) {
                currentSet.delete(slug);
            } else {
                currentSet.add(slug);
            }
            const nextStores = Array.from(currentSet);
            const currentInStoreOnly = Boolean(getState().search.inStoreOnly);

            if (canFilterLocally(nextStores, currentInStoreOnly)) {
                setState((s) => {
                    s.search.selectedStores = nextStores;
                });
                renderStorePills();
                renderSearchResults();
                return;
            }

            abortActiveSearch();
            setState((s) => {
                s.search.selectedStores = nextStores;
            });
            renderStorePills();
            const q = getState().search.query;
            if (q) {
                await runSearch(q);
            } else {
                renderSearchResults();
            }
        });
    }

    if (resultsEl) {
        attachSelectContainer(resultsEl, () => {});
        resultsEl.addEventListener("click", async (event) => {
            const pinBtn = event.target?.closest?.("button[data-pin-sku][data-pin-store]");
            if (!pinBtn) return;
            const storeSlug = pinBtn.dataset.pinStore;
            const skuId = pinBtn.dataset.pinSku;
            const item = (getState().search.results || []).find(
                (r) => String(r.store_slug) === String(storeSlug) && String(r.sku_id) === String(skuId)
            );
            if (!item) return;

            const card = pinBtn.closest?.("[data-search-card]") ?? null;
            const targetControl = card?.querySelector?.('[data-pin-target="true"]') ?? null;
            const categoryControl = card?.querySelector?.('[data-pin-category="true"]') ?? null;
            const rawTargetId = targetControl ? getSelectValue(targetControl) : "";
            const selectedProductId = rawTargetId ? Number(rawTargetId) : null;
            const rawCategory = categoryControl ? getSelectValue(categoryControl) : "";
            const selectedCategory = selectedProductId ? null : rawCategory || null;
            const linkingItemId = getState().groceryList?.linkingItemId ?? null;

            pinBtn.disabled = true;
            const originalHtml = pinBtn.innerHTML;
            pinBtn.textContent = "Pinning...";

            try {
                const payload = {
                    product_id: selectedProductId,
                    name: selectedProductId ? null : item.title,
                    target_query: selectedProductId ? null : getState().search.query || item.title,
                    unit_type: item.unit_type || null,
                    category: selectedCategory,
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
                await onPinnedCallback(saved, linkingItemId);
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
        .filter((store) => store.source_type !== "manual")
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
    const requestedStores = [...(getState().search.selectedStores || [])];
    const requestedInStoreOnly = Boolean(getState().search.inStoreOnly);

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
                stores: requestedStores,
                limit: 12,
                inStoreOnly: requestedInStoreOnly,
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
            s.search.lastFetchMeta = {
                query,
                cep: data.cep || cep,
                fetchedAllStores: requestedStores.length === 0,
                fetchedStores: new Set(requestedStores),
                fetchedInStoreOnly: requestedInStoreOnly,
            };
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
                s.search.lastFetchMeta = null;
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
    renderLinkingHint();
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

    const visibleResults = getVisibleSearchResults(search.results, search);
    const totalCount = Array.isArray(search.results) ? search.results.length : 0;
    const countLabel =
        visibleResults.length !== totalCount
            ? `${visibleResults.length} of ${totalCount} result(s)`
            : `${visibleResults.length} result(s)`;

    metaEl.classList.remove("hidden");
    metaEl.textContent = `${countLabel} for "${search.query}" · CEP ${activeCep}${search.inStoreOnly ? " · In-Store Only" : ""}${search.wholesaleOnly ? " · Wholesale Only" : ""}`;

    if (totalCount === 0) {
        resultsEl.innerHTML =
            '<div class="col-span-full rounded-lg border border-slate-800 bg-slate-900/50 p-4 text-center text-xs text-slate-400">No matching pickup offers found for this query/filter.</div>';
        return;
    }

    if (visibleResults.length === 0) {
        resultsEl.innerHTML =
            '<div class="col-span-full rounded-lg border border-slate-800 bg-slate-900/50 p-4 text-center text-xs text-slate-400">No pickup offers match your active client filters.</div>';
        return;
    }

    const targetOptions = [
        { value: "", label: "+ New watchlist product" },
        ...(compare.products || []).map((p) => ({
            value: String(p.product_id),
            label: `Attach to: ${p.name}`,
        })),
    ];

    const categoryOptions = [
        { value: "", label: "Aisle: Auto / None" },
        ...AISLE_CATEGORIES.map((cat) => ({ value: cat, label: cat })),
    ];

    resultsEl.innerHTML = visibleResults
        .map((item) => {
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

            const targetDropdownHtml = renderSelectHtml({
                name: "pin_target",
                value: "",
                options: targetOptions,
                ariaLabel: `Watchlist target for ${item.title}`,
                dataAttrs: { "pin-target": "true" },
                className: "min-w-0 flex-1",
                compact: true,
            });

            const categoryDropdownHtml = renderSelectHtml({
                name: "pin_category",
                value: "",
                options: categoryOptions,
                ariaLabel: `Aisle category for ${item.title}`,
                dataAttrs: { "pin-category": "true" },
                className: "min-w-0 flex-1",
                compact: true,
            });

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

                    <div class="space-y-2 border-t border-slate-800 pt-2.5">
                        <div class="flex items-baseline justify-between gap-2">
                            <div class="flex items-baseline gap-2">
                                <span class="tabular-nums text-lg font-bold text-slate-50">${formatBrl(item.price)}</span>
                                ${listPriceHtml}
                            </div>
                            <span class="tabular-nums text-xs font-medium text-slate-300">${formatUnitPrice(item.unit_price, item.unit_type)}</span>
                        </div>
                        ${wholesaleHtml}

                        <div class="flex items-center gap-2">
                            ${targetDropdownHtml}
                            <button
                                type="button"
                                data-pin-store="${escapeHtml(item.store_slug)}"
                                data-pin-sku="${escapeHtml(item.sku_id)}"
                                class="scout-btn-secondary inline-flex shrink-0 items-center gap-1 px-2.5 py-1 text-xs font-medium text-emerald-300"
                            >
                                <i data-lucide="pin" class="h-3.5 w-3.5"></i>
                                <span>Pin</span>
                            </button>
                        </div>
                        <div class="flex items-center gap-2">
                            ${categoryDropdownHtml}
                        </div>
                    </div>
                </article>
            `;
        })
        .join("");

    refreshIcons();
}
