/**
 * Categorized Grocery List panel grouped by Brazilian supermarket aisle (S1C-5).
 */

import {
    createGroceryListItem,
    deleteGroceryListItem,
    getGroceryList,
    updateGroceryListItem,
} from "./api.js";
import { setCartQuantities } from "./cart.js";
import { AISLE_CATEGORIES, escapeHtml, formatBrl, getState, refreshIcons, setState } from "./state.js";
import { attachSelectContainer, getSelectValue, mountSelect, renderSelectHtml } from "./ui-select.js";

let onSearchDealsCallback = async () => {};
let onSimulateFullListCallback = async () => {};
let showToastCallback = () => {};

function sortGroceryItems(items) {
    return (Array.isArray(items) ? items : []).slice().sort((a, b) => {
        const checkedDiff = Number(Boolean(a.checked)) - Number(Boolean(b.checked));
        if (checkedDiff !== 0) return checkedDiff;
        return Number(a.id || 0) - Number(b.id || 0);
    });
}

function findLowestInStockOffer(compareProduct) {
    if (!compareProduct || !Array.isArray(compareProduct.offers)) return null;
    let best = null;
    for (const offer of compareProduct.offers) {
        if (!offer.in_stock || offer.price === null || offer.price === undefined) continue;
        const price = Number(offer.price);
        if (best === null || price < best.price) {
            best = { price, storeName: offer.store_name };
        }
    }
    return best;
}

export function buildSimulatePayloadFromGroceryList(
    items = getState().groceryList.items,
    compareProducts = getState().compare.products
) {
    const validProductIds = new Set((compareProducts || []).map((p) => Number(p.product_id)));
    const qtyByProductId = new Map();
    let skippedUnlinkedCount = 0;
    let uncheckedCount = 0;

    for (const item of items || []) {
        if (item.checked) continue;
        uncheckedCount += 1;
        const pid = item.product_id !== null && item.product_id !== undefined ? Number(item.product_id) : null;
        if (!pid || !validProductIds.has(pid)) {
            skippedUnlinkedCount += 1;
            continue;
        }
        const qty = Math.max(1, Number(item.quantity || 1));
        const prev = qtyByProductId.get(pid) || 0;
        qtyByProductId.set(pid, Math.min(99, prev + qty));
    }

    const quantities = {};
    const linkedItems = [];
    for (const [productId, quantity] of qtyByProductId.entries()) {
        quantities[productId] = quantity;
        linkedItems.push({ product_id: productId, quantity });
    }

    return {
        quantities,
        linkedItems,
        skippedUnlinkedCount,
        uncheckedCount,
    };
}

function renderAddFormSelects() {
    if (typeof document === "undefined") return;
    const catContainer = document.getElementById("grocery-item-category-container");
    const prodContainer = document.getElementById("grocery-item-product-container");

    if (catContainer && !catContainer.querySelector?.('[data-scout-select="true"]')) {
        mountSelect(catContainer, {
            id: "grocery-item-category-select",
            name: "category",
            value: AISLE_CATEGORIES[0],
            options: AISLE_CATEGORIES.map((cat) => ({ value: cat, label: cat })),
            ariaLabel: "Grocery item aisle category",
            compact: true,
        });
    }

    if (prodContainer) {
        const existingEl = prodContainer.querySelector?.('[data-scout-select="true"]') ?? null;
        const currentVal = existingEl ? getSelectValue(existingEl) : "";
        const products = getState().compare.products || [];
        const validSet = new Set(products.map((p) => String(p.product_id)));
        const preservedVal = validSet.has(currentVal) ? currentVal : "";

        mountSelect(prodContainer, {
            id: "grocery-item-product-select",
            name: "product_id",
            value: preservedVal,
            options: [
                { value: "", label: "Optional: Link watchlist..." },
                ...products.map((p) => ({ value: String(p.product_id), label: p.name })),
            ],
            ariaLabel: "Optional watchlist product link",
            compact: true,
        });
    }
}

export async function refreshGroceryList() {
    setState((s) => {
        s.groceryList.loading = true;
        s.groceryList.error = null;
    });

    try {
        const items = await getGroceryList();
        setState((s) => {
            s.groceryList.loading = false;
            s.groceryList.items = sortGroceryItems(items);
        });
    } catch (err) {
        setState((s) => {
            s.groceryList.loading = false;
            s.groceryList.error = err.message;
        });
        showToastCallback(`Failed to load grocery list: ${err.message}`, "error");
    }

    renderGroceryList();
}

export function renderGroceryList() {
    if (typeof document === "undefined") return;
    renderAddFormSelects();

    const summaryEl = document.getElementById("grocery-list-summary");
    const pillsEl = document.getElementById("grocery-category-pills");
    const groupsEl = document.getElementById("grocery-list-groups");
    const emptyEl = document.getElementById("grocery-list-empty");
    if (!pillsEl || !groupsEl || !emptyEl) return;

    const { groceryList, compare } = getState();
    const items = Array.isArray(groceryList.items) ? groceryList.items : [];
    const activeFilter = groceryList.categoryFilter || "all";
    const compareById = new Map((compare.products || []).map((p) => [Number(p.product_id), p]));

    const countsByCategory = new Map(AISLE_CATEGORIES.map((cat) => [cat, 0]));
    let uncheckedCount = 0;
    let linkedCount = 0;

    for (const item of items) {
        if (!item.checked) uncheckedCount += 1;
        if (item.product_id && compareById.has(Number(item.product_id))) linkedCount += 1;
        const cat = item.category || AISLE_CATEGORIES[0];
        countsByCategory.set(cat, (countsByCategory.get(cat) || 0) + 1);
    }

    if (summaryEl) {
        summaryEl.textContent =
            items.length > 0
                ? `${items.length} item(s) · ${uncheckedCount} remaining · ${linkedCount} linked to watchlist`
                : "Organize items by Brazilian supermarket aisle, search deals, and simulate your Click & Collect basket.";
    }

    const allPill = `<button type="button" class="scout-pill tabular-nums" data-grocery-category-filter="all" aria-pressed="${activeFilter === "all" ? "true" : "false"}">All Aisles (${items.length})</button>`;
    const categoryPills = AISLE_CATEGORIES.map((cat) => {
        const count = countsByCategory.get(cat) || 0;
        const active = activeFilter === cat;
        return `<button type="button" class="scout-pill tabular-nums" data-grocery-category-filter="${escapeHtml(cat)}" aria-pressed="${active ? "true" : "false"}">${escapeHtml(cat)} (${count})</button>`;
    }).join("");
    pillsEl.innerHTML = `${allPill}${categoryPills}`;

    const visibleItems =
        activeFilter === "all" ? items : items.filter((item) => item.category === activeFilter);

    if (visibleItems.length === 0) {
        groupsEl.innerHTML = "";
        emptyEl.classList.remove("hidden");
        refreshIcons();
        return;
    }

    emptyEl.classList.add("hidden");

    const grouped = new Map();
    for (const cat of AISLE_CATEGORIES) {
        grouped.set(cat, []);
    }
    for (const item of sortGroceryItems(visibleItems)) {
        const cat = item.category || AISLE_CATEGORIES[0];
        if (!grouped.has(cat)) {
            grouped.set(cat, []);
        }
        grouped.get(cat).push(item);
    }

    const aisleOptions = AISLE_CATEGORIES.map((cat) => ({ value: cat, label: cat }));
    const productLinkOptions = [
        { value: "", label: "Unlinked" },
        ...(compare.products || []).map((p) => ({
            value: String(p.product_id),
            label: p.name,
        })),
    ];

    const groupsHtml = [];
    for (const [category, groupItems] of grouped.entries()) {
        if (groupItems.length === 0) continue;

        const rowsHtml = groupItems
            .map((item) => {
                const linkedProduct =
                    item.product_id !== null && item.product_id !== undefined
                        ? compareById.get(Number(item.product_id)) || null
                        : null;
                const bestOffer = findLowestInStockOffer(linkedProduct);
                const linkBadge = linkedProduct
                    ? `<span class="scout-badge scout-badge-instore tabular-nums">${escapeHtml(linkedProduct.name)}${bestOffer ? ` · ${formatBrl(bestOffer.price)}` : ""}</span>`
                    : '<span class="text-[11px] text-slate-500">Unlinked</span>';

                const catSelectHtml = renderSelectHtml({
                    name: `grocery_category_${item.id}`,
                    value: item.category || AISLE_CATEGORIES[0],
                    options: aisleOptions,
                    ariaLabel: `Aisle category for ${item.name}`,
                    dataAttrs: { "grocery-category": "true", "item-id": String(item.id) },
                    className: "w-44",
                    compact: true,
                });

                const productSelectHtml = renderSelectHtml({
                    name: `grocery_product_${item.id}`,
                    value: linkedProduct ? String(linkedProduct.product_id) : "",
                    options: productLinkOptions,
                    ariaLabel: `Watchlist link for ${item.name}`,
                    dataAttrs: { "grocery-product": "true", "item-id": String(item.id) },
                    className: "w-44",
                    compact: true,
                });

                return `
                    <div data-grocery-item-id="${item.id}" class="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-3 py-2 text-xs">
                        <div class="flex min-w-0 flex-1 items-center gap-2.5">
                            <input
                                type="checkbox"
                                data-grocery-action="toggle-check"
                                data-item-id="${item.id}"
                                ${item.checked ? "checked" : ""}
                                autocomplete="off"
                                aria-label="Mark ${escapeHtml(item.name)} checked"
                                class="h-4 w-4 shrink-0 rounded border-slate-600 bg-slate-900 text-emerald-500 focus:ring-emerald-500"
                            >
                            <div class="min-w-0 flex-1">
                                <div class="flex flex-wrap items-center gap-2">
                                    <span class="truncate font-medium ${item.checked ? "line-through text-slate-500" : "text-slate-100"}">${escapeHtml(item.name)}</span>
                                    ${linkBadge}
                                </div>
                            </div>
                        </div>

                        <div class="flex flex-wrap items-center gap-2">
                            <div class="flex items-center gap-1">
                                <button type="button" data-grocery-action="dec-qty" data-item-id="${item.id}" class="scout-btn-secondary h-6 w-6 text-center text-xs" aria-label="Decrease quantity">-</button>
                                <span class="tabular-nums w-6 text-center font-semibold text-slate-100">${Number(item.quantity || 1)}</span>
                                <button type="button" data-grocery-action="inc-qty" data-item-id="${item.id}" class="scout-btn-secondary h-6 w-6 text-center text-xs" aria-label="Increase quantity">+</button>
                            </div>

                            ${catSelectHtml}
                            ${productSelectHtml}

                            <button
                                type="button"
                                data-grocery-action="search-deals"
                                data-item-id="${item.id}"
                                class="scout-btn-secondary inline-flex items-center gap-1 px-2.5 py-1 text-xs font-medium text-sky-300"
                            >
                                <i data-lucide="search" class="h-3.5 w-3.5"></i>
                                <span>Search Deals</span>
                            </button>

                            <button
                                type="button"
                                data-grocery-action="delete"
                                data-item-id="${item.id}"
                                class="scout-btn-secondary inline-flex items-center px-2 py-1 text-xs text-rose-300"
                                title="Delete grocery item"
                                aria-label="Delete ${escapeHtml(item.name)}"
                            >
                                <i data-lucide="trash-2" class="h-3.5 w-3.5"></i>
                            </button>
                        </div>
                    </div>
                `;
            })
            .join("");

        groupsHtml.push(`
            <div data-aisle-group="${escapeHtml(category)}" class="scout-card p-3 space-y-2">
                <div class="flex items-center justify-between gap-2">
                    <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-300">${escapeHtml(category)}</h3>
                    <span class="scout-badge scout-badge-aisle tabular-nums">${groupItems.length}</span>
                </div>
                <div class="space-y-1.5">
                    ${rowsHtml}
                </div>
            </div>
        `);
    }

    groupsEl.innerHTML = groupsHtml.join("");
    refreshIcons();
}

export async function simulateFullList() {
    const { quantities, linkedItems, skippedUnlinkedCount } = buildSimulatePayloadFromGroceryList();
    if (linkedItems.length === 0) {
        showToastCallback(
            "Link or pin at least one unchecked item via 'Search Deals' before simulating.",
            "warn"
        );
        return false;
    }

    setCartQuantities(quantities);
    await onSimulateFullListCallback();

    const cartSection = typeof document !== "undefined" ? document.getElementById("cart-section") : null;
    if (cartSection && typeof cartSection.scrollIntoView === "function") {
        cartSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    if (skippedUnlinkedCount > 0) {
        showToastCallback(
            `Simulated ${linkedItems.length} tracked item(s); skipped ${skippedUnlinkedCount} unlinked item(s).`,
            "warn"
        );
    } else {
        showToastCallback(`Simulated ${linkedItems.length} tracked grocery list item(s).`, "ok");
    }
    return true;
}

function upsertLocalItem(updated) {
    setState((s) => {
        const idx = s.groceryList.items.findIndex((i) => Number(i.id) === Number(updated.id));
        if (idx >= 0) {
            s.groceryList.items[idx] = updated;
        } else {
            s.groceryList.items.push(updated);
        }
        s.groceryList.items = sortGroceryItems(s.groceryList.items);
    });
}

export function initGroceryList({ onSearchDeals, onSimulateFullList, showToast } = {}) {
    onSearchDealsCallback = onSearchDeals || (async () => {});
    onSimulateFullListCallback = onSimulateFullList || (async () => {});
    showToastCallback = showToast || (() => {});

    const form = document.getElementById("grocery-add-form");
    const nameInput = document.getElementById("grocery-item-name");
    const qtyInput = document.getElementById("grocery-item-qty");
    const catContainer = document.getElementById("grocery-item-category-container");
    const prodContainer = document.getElementById("grocery-item-product-container");
    const pillsEl = document.getElementById("grocery-category-pills");
    const groupsEl = document.getElementById("grocery-list-groups");
    const simulateBtn = document.getElementById("grocery-simulate-btn");

    renderAddFormSelects();

    if (form) {
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const name = nameInput ? nameInput.value.trim() : "";
            if (!name) {
                showToastCallback("Enter a grocery item name.", "warn");
                return;
            }
            const catSelect = catContainer?.querySelector?.('[data-scout-select="true"]') ?? null;
            const prodSelect = prodContainer?.querySelector?.('[data-scout-select="true"]') ?? null;
            const category = (catSelect ? getSelectValue(catSelect) : "") || AISLE_CATEGORIES[0];
            const rawPid = prodSelect ? getSelectValue(prodSelect) : "";
            const productId = rawPid ? Number(rawPid) : null;
            const quantity = Math.max(1, Math.min(99, Number(qtyInput?.value || 1) || 1));

            try {
                const created = await createGroceryListItem({
                    name,
                    category,
                    quantity,
                    product_id: productId,
                });
                upsertLocalItem(created);
                if (nameInput) nameInput.value = "";
                if (qtyInput) qtyInput.value = "1";
                renderGroceryList();
                showToastCallback(`Added "${created.name}" to ${created.category}.`, "ok");
            } catch (err) {
                showToastCallback(`Add item failed: ${err.message}`, "error");
            }
        });
    }

    if (pillsEl) {
        pillsEl.addEventListener("click", (event) => {
            const btn = event.target?.closest?.("button[data-grocery-category-filter]");
            if (!btn) return;
            const nextFilter = btn.dataset.groceryCategoryFilter || "all";
            setState((s) => {
                s.groceryList.categoryFilter = nextFilter;
            });
            renderGroceryList();
        });
    }

    if (simulateBtn) {
        simulateBtn.addEventListener("click", async () => {
            await simulateFullList();
        });
    }

    if (groupsEl) {
        attachSelectContainer(groupsEl, async ({ value, selectEl }) => {
            const itemId = Number(selectEl?.dataset?.itemId);
            if (!itemId) return;

            if (selectEl?.dataset?.groceryCategory !== undefined) {
                try {
                    const updated = await updateGroceryListItem(itemId, { category: value });
                    upsertLocalItem(updated);
                    renderGroceryList();
                    showToastCallback(`Moved "${updated.name}" to ${updated.category}.`, "ok");
                } catch (err) {
                    showToastCallback(`Category update failed: ${err.message}`, "error");
                }
                return;
            }

            if (selectEl?.dataset?.groceryProduct !== undefined) {
                const nextProductId = value ? Number(value) : null;
                try {
                    const updated = await updateGroceryListItem(itemId, { product_id: nextProductId });
                    upsertLocalItem(updated);
                    renderGroceryList();
                    showToastCallback(
                        nextProductId
                            ? `Linked "${updated.name}" to watchlist product.`
                            : `Unlinked "${updated.name}".`,
                        "ok"
                    );
                } catch (err) {
                    showToastCallback(`Link update failed: ${err.message}`, "error");
                }
            }
        });

        groupsEl.addEventListener("change", async (event) => {
            const checkbox = event.target?.closest?.('input[data-grocery-action="toggle-check"]');
            if (!checkbox) return;
            const itemId = Number(checkbox.dataset.itemId);
            if (!itemId) return;
            try {
                const updated = await updateGroceryListItem(itemId, {
                    checked: Boolean(checkbox.checked),
                });
                upsertLocalItem(updated);
                renderGroceryList();
            } catch (err) {
                showToastCallback(`Update failed: ${err.message}`, "error");
            }
        });

        groupsEl.addEventListener("click", async (event) => {
            const btn = event.target?.closest?.("button[data-grocery-action]");
            if (!btn) return;
            const action = btn.dataset.groceryAction;
            const itemId = Number(btn.dataset.itemId);
            if (!itemId) return;

            const item = (getState().groceryList.items || []).find((i) => Number(i.id) === itemId);
            if (!item) return;

            if (action === "dec-qty" || action === "inc-qty") {
                const delta = action === "inc-qty" ? 1 : -1;
                const nextQty = Math.max(1, Math.min(99, Number(item.quantity || 1) + delta));
                if (nextQty === Number(item.quantity || 1)) return;
                try {
                    const updated = await updateGroceryListItem(itemId, { quantity: nextQty });
                    upsertLocalItem(updated);
                    renderGroceryList();
                } catch (err) {
                    showToastCallback(`Quantity update failed: ${err.message}`, "error");
                }
                return;
            }

            if (action === "search-deals") {
                setState((s) => {
                    s.groceryList.linkingItemId = item.product_id ? null : item.id;
                });
                const queryInput = document.getElementById("search-query");
                if (queryInput) {
                    queryInput.value = item.name;
                }
                const searchSection = document.getElementById("search-section");
                if (searchSection && typeof searchSection.scrollIntoView === "function") {
                    searchSection.scrollIntoView({ behavior: "smooth", block: "start" });
                }
                await onSearchDealsCallback(item);
                return;
            }

            if (action === "delete") {
                btn.disabled = true;
                try {
                    await deleteGroceryListItem(itemId);
                    setState((s) => {
                        s.groceryList.items = s.groceryList.items.filter(
                            (entry) => Number(entry.id) !== itemId
                        );
                        if (Number(s.groceryList.linkingItemId) === itemId) {
                            s.groceryList.linkingItemId = null;
                        }
                    });
                    renderGroceryList();
                    showToastCallback(`Removed "${item.name}" from grocery list.`, "ok");
                } catch (err) {
                    showToastCallback(`Delete failed: ${err.message}`, "error");
                    btn.disabled = false;
                }
            }
        });
    }

    renderGroceryList();
}
