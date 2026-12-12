/**
 * Click & Collect Split-Cart Simulator panel (S1C-3).
 */

import { simulateCart } from "./api.js";
import { escapeHtml, formatBrl, getState, refreshIcons, safeHttpUrl, setState } from "./state.js";

const MISSING_REASON_LABELS = {
    not_linked: "Not linked at store",
    out_of_stock: "Out of stock",
    not_in_store_now: "Not in-store today (transfer only)",
};

export function initCart() {
    const itemsListEl = document.getElementById("cart-items-list");
    const clearBtn = document.getElementById("cart-clear-btn");
    const inStoreToggle = document.getElementById("cart-in-store-only");
    const wholesaleToggle = document.getElementById("cart-use-wholesale");

    if (itemsListEl) {
        itemsListEl.addEventListener("click", async (event) => {
            const btn = event.target.closest("button[data-cart-action]");
            if (!btn) return;
            const productId = Number(btn.dataset.productId);
            const action = btn.dataset.cartAction;
            if (!productId) return;

            if (action === "inc") {
                adjustCartQuantity(productId, 1);
            } else if (action === "dec") {
                adjustCartQuantity(productId, -1);
            } else if (action === "remove") {
                removeCartItem(productId);
            }
            await runCartSimulation();
        });
    }

    if (clearBtn) {
        clearBtn.addEventListener("click", async () => {
            setState((s) => {
                s.cart.quantities = {};
                s.cart.simulation = null;
                s.cart.error = null;
            });
            renderCart();
        });
    }

    if (inStoreToggle) {
        inStoreToggle.addEventListener("change", async () => {
            setState((s) => {
                s.cart.inStoreOnly = Boolean(inStoreToggle.checked);
            });
            await runCartSimulation();
        });
    }

    if (wholesaleToggle) {
        wholesaleToggle.addEventListener("change", async () => {
            setState((s) => {
                s.cart.useWholesale = Boolean(wholesaleToggle.checked);
            });
            await runCartSimulation();
        });
    }
}

export function adjustCartQuantity(productId, delta) {
    setState((s) => {
        const current = Number(s.cart.quantities[productId] || 0);
        const next = Math.min(99, current + delta);
        if (next <= 0) {
            delete s.cart.quantities[productId];
        } else {
            s.cart.quantities[productId] = next;
        }
    });
}

export function removeCartItem(productId) {
    setState((s) => {
        delete s.cart.quantities[productId];
    });
}

export function addAllWatchlistToCart() {
    const products = getState().compare.products || [];
    if (products.length === 0) return false;
    setState((s) => {
        for (const p of products) {
            if (!s.cart.quantities[p.product_id]) {
                s.cart.quantities[p.product_id] = 1;
            }
        }
    });
    return true;
}

export async function runCartSimulation() {
    const { cart, compare } = getState();
    const validIds = new Set((compare.products || []).map((p) => p.product_id));

    // Prune any deleted product IDs from local cart quantities
    for (const idStr of Object.keys(cart.quantities)) {
        if (!validIds.has(Number(idStr))) {
            delete cart.quantities[idStr];
        }
    }

    const items = Object.entries(cart.quantities)
        .map(([productId, quantity]) => ({
            product_id: Number(productId),
            quantity: Number(quantity),
        }))
        .filter((item) => item.quantity > 0);

    if (items.length === 0) {
        setState((s) => {
            s.cart.loading = false;
            s.cart.error = null;
            s.cart.simulation = null;
        });
        renderCart();
        return;
    }

    setState((s) => {
        s.cart.loading = true;
        s.cart.error = null;
    });
    renderCart();

    try {
        const simulation = await simulateCart({
            items,
            inStoreOnly: cart.inStoreOnly,
            useWholesale: cart.useWholesale,
        });
        setState((s) => {
            s.cart.loading = false;
            s.cart.simulation = simulation;
        });
    } catch (err) {
        setState((s) => {
            s.cart.loading = false;
            s.cart.error = err.message;
        });
    }
    renderCart();
}

export function renderCart() {
    const listEl = document.getElementById("cart-items-list");
    const emptyEl = document.getElementById("cart-empty");
    const resultsEl = document.getElementById("cart-results");
    if (!listEl || !emptyEl || !resultsEl) return;

    const { cart, compare } = getState();
    const productById = new Map((compare.products || []).map((p) => [p.product_id, p]));
    const entries = Object.entries(cart.quantities).filter(([, qty]) => Number(qty) > 0);

    if (entries.length === 0) {
        listEl.innerHTML = "";
        emptyEl.classList.remove("hidden");
        resultsEl.innerHTML =
            '<div class="scout-card flex h-full items-center justify-center p-6 text-xs text-slate-400">Basket simulation results will appear here once at least one product is in your cart.</div>';
        return;
    }

    emptyEl.classList.add("hidden");
    listEl.innerHTML = entries
        .map(([idStr, qty]) => {
            const productId = Number(idStr);
            const prod = productById.get(productId);
            const name = prod ? prod.name : `Product #${productId}`;
            return `
                <div class="flex items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-2 text-xs">
                    <span class="min-w-0 flex-1 truncate font-medium text-slate-200">${escapeHtml(name)}</span>
                    <div class="flex items-center gap-1.5">
                        <button type="button" data-cart-action="dec" data-product-id="${productId}" class="scout-btn-secondary h-6 w-6 text-center text-xs">-</button>
                        <span class="tabular-nums w-6 text-center font-semibold text-slate-100">${Number(qty)}</span>
                        <button type="button" data-cart-action="inc" data-product-id="${productId}" class="scout-btn-secondary h-6 w-6 text-center text-xs">+</button>
                        <button type="button" data-cart-action="remove" data-product-id="${productId}" class="ml-1 text-slate-400 hover:text-rose-400" title="Remove">
                            <i data-lucide="x" class="h-3.5 w-3.5"></i>
                        </button>
                    </div>
                </div>
            `;
        })
        .join("");

    if (cart.loading) {
        resultsEl.innerHTML =
            '<div class="scout-card flex h-full items-center justify-center p-6 text-xs text-slate-400">Simulating Click &amp; Collect split-cart...</div>';
        refreshIcons();
        return;
    }

    if (cart.error) {
        resultsEl.innerHTML = `<div class="scout-card border-rose-500/40 p-4 text-xs text-rose-300">Simulation error: ${escapeHtml(cart.error)}</div>`;
        refreshIcons();
        return;
    }

    const sim = cart.simulation;
    if (!sim) {
        refreshIcons();
        return;
    }

    const bestSingle = sim.best_single_store;
    const split = sim.optimal_split;
    const savingsText =
        sim.savings_vs_best_single > 0
            ? `Save ${formatBrl(sim.savings_vs_best_single)} (${Number(sim.savings_pct || 0).toFixed(1)}%)`
            : "No multi-store price savings on current basket";

    const bannerTone = sim.recommend_split
        ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
        : "border-slate-700 bg-slate-900/70 text-slate-300";

    const bannerNote = sim.full_cart_only_via_split
        ? "Full basket is only achievable by splitting across stores."
        : sim.recommend_split
          ? "Multi-store split is cheaper than any single store."
          : "Single-store pickup matches or beats splitting.";

    const singleStoreOptions = Array.isArray(sim.single_store_options) ? sim.single_store_options : [];
    const singleStoreListHtml =
        singleStoreOptions.length > 0
            ? `
                <div class="border-t border-slate-800 pt-2 space-y-1">
                    <div class="text-[10px] font-semibold uppercase tracking-wider text-slate-400">All Active Stores</div>
                    <ul class="space-y-1 text-[11px]">
                        ${singleStoreOptions
                            .map((opt) => {
                                const totalItems = opt.available_count + opt.missing_count;
                                const isBest = bestSingle && opt.store_slug === bestSingle.store_slug;
                                return `
                                    <li class="flex items-center justify-between gap-2 ${isBest ? "text-emerald-300 font-medium" : "text-slate-300"}">
                                        <span class="min-w-0 truncate">${escapeHtml(opt.store_name)} <span class="text-slate-400">(${opt.available_count}/${totalItems})</span></span>
                                        <span class="tabular-nums shrink-0">${formatBrl(opt.total_price)}</span>
                                    </li>
                                `;
                            })
                            .join("")}
                    </ul>
                </div>
            `
            : "";

    const singleStoreHtml = bestSingle
        ? `
            <div class="scout-card min-w-0 p-3.5 space-y-2">
                <div class="flex items-center justify-between gap-2">
                    <span class="text-xs font-semibold uppercase tracking-wider text-slate-400">Best Single-Store</span>
                    <span class="scout-badge ${bestSingle.complete_coverage ? "scout-badge-instore" : "scout-badge-transfer"}">
                        ${bestSingle.available_count}/${bestSingle.available_count + bestSingle.missing_count} items
                    </span>
                </div>
                <div class="flex items-baseline justify-between gap-2">
                    <div class="min-w-0 flex-1">
                        <div class="truncate text-sm font-semibold text-slate-100">${escapeHtml(bestSingle.store_name)}</div>
                        ${renderBranchLocationMeta(bestSingle)}
                    </div>
                    <div class="tabular-nums shrink-0 text-lg font-bold text-slate-50">${formatBrl(bestSingle.total_price)}</div>
                </div>
                ${renderMissingList(bestSingle.missing_items)}
                ${singleStoreListHtml}
            </div>
        `
        : "";

    const splitGroupsHtml = (split.store_groups || [])
        .map(
            (group) => `
            <div class="min-w-0 rounded-md border border-slate-800 bg-slate-900/70 p-2.5 space-y-1.5">
                <div class="flex items-center justify-between gap-2 text-xs">
                    <span class="min-w-0 truncate font-semibold text-emerald-300">${escapeHtml(group.store_name)}</span>
                    <span class="tabular-nums shrink-0 font-bold text-slate-100">${formatBrl(group.store_subtotal)}</span>
                </div>
                ${renderBranchLocationMeta(group)}
                <ul class="space-y-1 text-[11px] text-slate-300">
                    ${(group.items || [])
                        .map((line) => {
                            const wholesaleBadge = line.wholesale_applied
                                ? `<span class="scout-badge scout-badge-wholesale tabular-nums shrink-0">Bulk ${line.wholesale_min_qty ? `${Number(line.wholesale_min_qty)}+ ` : ""}${formatBrl(line.unit_price_paid)}</span>`
                                : "";
                            return `
                                <li class="flex items-center justify-between gap-2">
                                    <span class="min-w-0 flex-1 truncate">${Number(line.quantity)}x ${escapeHtml(line.product_name)}</span>
                                    ${wholesaleBadge}
                                    <span class="tabular-nums shrink-0 text-slate-200">${formatBrl(line.line_subtotal)}</span>
                                </li>
                            `;
                        })
                        .join("")}
                </ul>
            </div>
        `
        )
        .join("");

    const splitHtml = `
        <div class="scout-card min-w-0 p-3.5 space-y-2.5 ${sim.recommend_split ? "scout-offer-best" : ""}">
            <div class="flex items-center justify-between gap-2">
                <span class="text-xs font-semibold uppercase tracking-wider text-emerald-400">Optimal Split-Cart</span>
                <span class="scout-badge scout-badge-instore">${split.store_count} store(s) · ${split.covered_count} item(s)</span>
            </div>
            <div class="flex items-baseline justify-between gap-2">
                <span class="text-xs text-slate-300">Combined pickup total</span>
                <span class="tabular-nums text-lg font-bold text-emerald-300">${formatBrl(split.total_price)}</span>
            </div>
            <div class="space-y-2">${splitGroupsHtml || '<div class="text-xs text-slate-400">No eligible store offers found.</div>'}</div>
            ${renderMissingList(split.unavailable_items, "Unavailable at all stores")}
        </div>
    `;

    resultsEl.innerHTML = `
        <div class="space-y-3">
            <div class="rounded-lg border px-3.5 py-2.5 text-xs ${bannerTone}">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <span class="font-semibold tabular-nums">${savingsText}</span>
                    <span>${bannerNote}</span>
                </div>
            </div>
            <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
                ${singleStoreHtml}
                ${splitHtml}
            </div>
        </div>
    `;

    refreshIcons();
}

function renderBranchLocationMeta(branch) {
    if (!branch) return "";
    const branchName = branch.pickup_branch_name || "";
    const neighborhood = branch.branch_neighborhood || "";
    const address = branch.branch_address || "";
    const mapsHref = safeHttpUrl(branch.maps_url);
    const locationText = [branchName, neighborhood].filter(Boolean).join(" · ");
    if (!locationText && !mapsHref) {
        return "";
    }
    const mapsHtml = mapsHref
        ? `<a href="${escapeHtml(mapsHref)}" target="_blank" rel="noopener noreferrer" class="inline-flex shrink-0 items-center gap-1 text-sky-400 hover:text-sky-300 hover:underline" title="${escapeHtml(address || "Open branch in Google Maps")}"><i data-lucide="map-pin" class="h-3 w-3"></i><span>Maps</span></a>`
        : "";
    return `
        <div class="min-w-0 flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <span class="min-w-0 truncate" title="${escapeHtml(address || locationText)}">${escapeHtml(locationText || "Pickup branch")}</span>
            ${mapsHtml}
        </div>
    `;
}

function renderMissingList(items, heading = "Missing items") {
    if (!items || items.length === 0) return "";
    return `
        <div class="rounded border border-rose-500/30 bg-rose-500/10 p-2 text-[11px] text-rose-200">
            <div class="mb-1 font-semibold">${escapeHtml(heading)}:</div>
            <ul class="space-y-0.5">
                ${items
                    .map((item) => {
                        const reason = MISSING_REASON_LABELS[item.reason] || item.reason;
                        return `<li>${Number(item.quantity)}x ${escapeHtml(item.product_name)} — ${escapeHtml(reason)}</li>`;
                    })
                    .join("")}
            </ul>
        </div>
    `;
}
