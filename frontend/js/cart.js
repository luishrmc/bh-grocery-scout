/**
 * Click & Collect Split-Cart Simulator panel (S1C-3 / S1C-6 / S1C-8).
 */

import { exportCartCsv, simulateCart } from "./api.js";
import { renderChecklist } from "./checklist.js";
import { escapeHtml, formatBrl, formatTravelMeta, getState, refreshIcons, safeHttpUrl, setState } from "./state.js";
import { mountSelect, setSelectValue } from "./ui-select.js";

const MISSING_REASON_LABELS = {
    not_linked: "Not linked at store",
    out_of_stock: "Out of stock",
    not_in_store_now: "Not in-store today (transfer only)",
};

const boundCartEls = new WeakSet();
let toastHandler = null;

function resolveLandedTotal(obj, fallbackKey = "total_price") {
    if (!obj) return 0;
    if (obj.landed_total !== null && obj.landed_total !== undefined) {
        return Number(obj.landed_total);
    }
    return Number(obj[fallbackKey] ?? 0);
}

function renderFeeBreakdown(obj, mode, itemsKey = "items_subtotal") {
    if (!obj) return "";
    const hasFeeFields =
        obj.landed_total !== undefined ||
        obj.fee_total !== undefined ||
        obj.transport_fee !== undefined ||
        obj.delivery_fee !== undefined;
    if (!hasFeeFields) return "";

    const itemsVal = Number(obj[itemsKey] ?? obj.items_subtotal ?? obj.store_subtotal ?? obj.total_price ?? 0);
    let feeLabel;
    if (mode === "delivery") {
        const deliveryFee = Number(obj.delivery_fee ?? obj.fee_total ?? 0);
        feeLabel = deliveryFee > 0 ? `Delivery: ${formatBrl(deliveryFee)}` : "Free delivery";
    } else {
        const transportFee = Number(obj.transport_fee ?? obj.fee_total ?? 0);
        feeLabel = `Transport: ${formatBrl(transportFee)}`;
    }
    return `<div class="tabular-nums text-[11px] text-slate-400">Items: ${formatBrl(itemsVal)} · ${feeLabel}</div>`;
}

function renderMinOrderBadge(obj) {
    if (!obj?.below_min_order) return "";
    const minReq = Number(obj.min_order_required ?? 0);
    const shortfall = Number(obj.min_order_shortfall ?? 0);
    const slug = obj.store_slug || "";
    const rulesBtn = slug
        ? `<button type="button" data-store-rules-trigger="true" data-store-slug="${escapeHtml(slug)}" class="scout-btn-secondary px-2 py-0.5 text-[11px] text-slate-300">Rules</button>`
        : "";
    return `
        <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
            <span class="scout-badge scout-badge-min-order tabular-nums">Min order ${formatBrl(minReq)} (short ${formatBrl(shortfall)})</span>
            ${rulesBtn}
        </div>
    `;
}

function syncTransportCheckboxState() {
    const includeTransportToggle = document.getElementById("cart-include-transport");
    if (!includeTransportToggle) return;
    const { cart } = getState();
    const isDelivery = cart.fulfillmentMode === "delivery";
    includeTransportToggle.checked = cart.includeTransportCost !== false;
    includeTransportToggle.disabled = isDelivery;
}

function getActiveCartItems() {
    const { cart } = getState();
    return Object.entries(cart.quantities || {})
        .map(([productId, quantity]) => ({
            product_id: Number(productId),
            quantity: Number(quantity),
        }))
        .filter((item) => item.product_id > 0 && item.quantity > 0);
}

export async function exportCurrentCartCsv() {
    const items = getActiveCartItems();
    if (items.length === 0) {
        toastHandler?.("Add at least one item to your basket before exporting CSV.", "warn");
        return null;
    }

    const exportBtn = document.getElementById("cart-export-csv-btn");
    if (exportBtn) exportBtn.disabled = true;

    const { cart } = getState();
    try {
        const result = await exportCartCsv({
            items,
            inStoreOnly: cart.inStoreOnly,
            useWholesale: cart.useWholesale,
            fulfillmentMode: cart.fulfillmentMode || "pickup",
            includeTransportCost: cart.includeTransportCost !== false,
            strategy: "optimal_split",
        });

        if (typeof document !== "undefined" && typeof document.createElement === "function") {
            const hasObjectUrl =
                typeof globalThis.URL?.createObjectURL === "function" && result.blob;
            const href = hasObjectUrl
                ? globalThis.URL.createObjectURL(result.blob)
                : `data:text/csv;charset=utf-8,${encodeURIComponent(result.text || "")}`;
            const link = document.createElement("a");
            link.setAttribute?.("href", href);
            link.setAttribute?.("download", result.filename);
            link.href = href;
            link.download = result.filename;
            if (link.style) link.style.display = "none";
            document.body?.appendChild?.(link);
            link.click?.();
            link.remove?.();
            if (hasObjectUrl && typeof globalThis.URL?.revokeObjectURL === "function") {
                globalThis.URL.revokeObjectURL(href);
            }
        }

        toastHandler?.(`Exported ${result.filename}.`, "ok");
        return result;
    } catch (err) {
        toastHandler?.(`CSV export failed: ${err.message}`, "error");
        return null;
    } finally {
        if (exportBtn) exportBtn.disabled = false;
    }
}

export function initCart({ showToast } = {}) {
    if (typeof showToast === "function") {
        toastHandler = showToast;
    }

    const itemsListEl = document.getElementById("cart-items-list");
    const clearBtn = document.getElementById("cart-clear-btn");
    const inStoreToggle = document.getElementById("cart-in-store-only");
    const wholesaleToggle = document.getElementById("cart-use-wholesale");
    const includeTransportToggle = document.getElementById("cart-include-transport");
    const fulfillmentContainer = document.getElementById("cart-fulfillment-container");
    const exportCsvBtn = document.getElementById("cart-export-csv-btn");

    if (fulfillmentContainer && !boundCartEls.has(fulfillmentContainer)) {
        boundCartEls.add(fulfillmentContainer);
        mountSelect(
            fulfillmentContainer,
            {
                id: "cart-fulfillment-select",
                name: "fulfillment_mode",
                value: getState().cart.fulfillmentMode || "pickup",
                options: [
                    { value: "pickup", label: "Pickup (Click & Collect)" },
                    { value: "delivery", label: "Home Delivery" },
                ],
                ariaLabel: "Fulfillment mode",
                compact: true,
            },
            async ({ value }) => {
                const nextMode = value === "delivery" ? "delivery" : "pickup";
                setState((s) => {
                    s.cart.fulfillmentMode = nextMode;
                });
                syncTransportCheckboxState();
                await runCartSimulation();
            }
        );
    }

    if (includeTransportToggle && !boundCartEls.has(includeTransportToggle)) {
        boundCartEls.add(includeTransportToggle);
        syncTransportCheckboxState();
        includeTransportToggle.addEventListener("change", async () => {
            setState((s) => {
                s.cart.includeTransportCost = Boolean(includeTransportToggle.checked);
            });
            await runCartSimulation();
        });
    }

    if (exportCsvBtn && !boundCartEls.has(exportCsvBtn)) {
        boundCartEls.add(exportCsvBtn);
        exportCsvBtn.addEventListener("click", async () => {
            await exportCurrentCartCsv();
        });
    }

    if (itemsListEl && !boundCartEls.has(itemsListEl)) {
        boundCartEls.add(itemsListEl);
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

    if (clearBtn && !boundCartEls.has(clearBtn)) {
        boundCartEls.add(clearBtn);
        clearBtn.addEventListener("click", async () => {
            setState((s) => {
                s.cart.quantities = {};
                s.cart.simulation = null;
                s.cart.error = null;
            });
            renderCart();
        });
    }

    if (inStoreToggle && !boundCartEls.has(inStoreToggle)) {
        boundCartEls.add(inStoreToggle);
        inStoreToggle.addEventListener("change", async () => {
            setState((s) => {
                s.cart.inStoreOnly = Boolean(inStoreToggle.checked);
            });
            await runCartSimulation();
        });
    }

    if (wholesaleToggle && !boundCartEls.has(wholesaleToggle)) {
        boundCartEls.add(wholesaleToggle);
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

export function setCartQuantities(quantities) {
    setState((s) => {
        const next = {};
        for (const [rawId, rawQty] of Object.entries(quantities || {})) {
            const productId = Number(rawId);
            const qty = Math.min(99, Math.max(0, Number(rawQty) || 0));
            if (productId > 0 && qty > 0) {
                next[productId] = qty;
            }
        }
        s.cart.quantities = next;
    });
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

    const items = getActiveCartItems();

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
            fulfillmentMode: cart.fulfillmentMode || "pickup",
            includeTransportCost: cart.includeTransportCost !== false,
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

    syncTransportCheckboxState();
    const fulfillmentSelect = document.getElementById("cart-fulfillment-select");
    if (fulfillmentSelect) {
        setSelectValue(fulfillmentSelect, getState().cart.fulfillmentMode || "pickup", { silent: true });
    }

    const { cart, compare } = getState();
    const productById = new Map((compare.products || []).map((p) => [p.product_id, p]));
    const entries = Object.entries(cart.quantities).filter(([, qty]) => Number(qty) > 0);

    if (entries.length === 0) {
        listEl.innerHTML = "";
        emptyEl.classList.remove("hidden");
        resultsEl.innerHTML =
            '<div class="scout-card flex h-full items-center justify-center p-6 text-xs text-slate-400">Basket simulation results will appear here once at least one product is in your cart.</div>';
        renderChecklist();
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
        renderChecklist();
        return;
    }

    if (cart.error) {
        resultsEl.innerHTML = `<div class="scout-card border-rose-500/40 p-4 text-xs text-rose-300">Simulation error: ${escapeHtml(cart.error)}</div>`;
        refreshIcons();
        renderChecklist();
        return;
    }

    const sim = cart.simulation;
    if (!sim) {
        refreshIcons();
        renderChecklist();
        return;
    }

    const simMode = sim.fulfillment_mode || cart.fulfillmentMode || "pickup";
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
          : simMode === "delivery"
            ? "Single-store delivery matches or beats splitting."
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
                                const optManualBadge =
                                    opt.source_type === "manual"
                                        ? '<span class="scout-badge scout-badge-manual ml-1">Manual</span>'
                                        : "";
                                const optTravel = formatTravelMeta(opt);
                                const optTravelHtml = optTravel
                                    ? ` <span class="tabular-nums text-[10px] text-slate-400">· ${escapeHtml(optTravel)}</span>`
                                    : "";
                                const optMinOrderHtml = opt.below_min_order
                                    ? ` <span class="scout-badge scout-badge-min-order tabular-nums ml-1">Short ${formatBrl(opt.min_order_shortfall ?? 0)}</span>`
                                    : "";
                                return `
                                    <li class="flex items-center justify-between gap-2 ${isBest ? "text-emerald-300 font-medium" : "text-slate-300"}">
                                        <span class="min-w-0 truncate">${escapeHtml(opt.store_name)}${optManualBadge} <span class="text-slate-400">(${opt.available_count}/${totalItems})</span>${optTravelHtml}${optMinOrderHtml}</span>
                                        <span class="tabular-nums shrink-0">${formatBrl(resolveLandedTotal(opt, "total_price"))}</span>
                                    </li>
                                `;
                            })
                            .join("")}
                    </ul>
                </div>
            `
            : "";

    const bestSingleManualBadge =
        bestSingle?.source_type === "manual"
            ? '<span class="scout-badge scout-badge-manual ml-1.5">Manual</span>'
            : "";
    const bestSingleRoundTripHtml =
        bestSingle &&
        bestSingle.round_trip_km !== null &&
        bestSingle.round_trip_km !== undefined &&
        bestSingle.round_trip_minutes !== null &&
        bestSingle.round_trip_minutes !== undefined
            ? `<div class="tabular-nums text-[11px] text-slate-400">Round-trip: ${Number(bestSingle.round_trip_km).toFixed(1)} km · ~${Math.round(Number(bestSingle.round_trip_minutes))} min</div>`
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
                    <div class="min-w-0 flex-1 space-y-0.5">
                        <div class="truncate text-sm font-semibold text-slate-100">${escapeHtml(bestSingle.store_name)}${bestSingleManualBadge}</div>
                        ${renderBranchLocationMeta(bestSingle)}
                        ${bestSingleRoundTripHtml}
                        ${renderFeeBreakdown(bestSingle, simMode, "items_subtotal")}
                    </div>
                    <div class="tabular-nums shrink-0 text-lg font-bold text-slate-50">${formatBrl(resolveLandedTotal(bestSingle, "total_price"))}</div>
                </div>
                ${renderMinOrderBadge(bestSingle)}
                ${renderMissingList(bestSingle.missing_items)}
                ${singleStoreListHtml}
            </div>
        `
        : "";

    const splitGroupsHtml = (split.store_groups || [])
        .map((group) => {
            const groupManualBadge =
                group.source_type === "manual"
                    ? '<span class="scout-badge scout-badge-manual ml-1.5">Manual</span>'
                    : "";
            return `
            <div class="min-w-0 rounded-md border border-slate-800 bg-slate-900/70 p-2.5 space-y-1.5">
                <div class="flex items-center justify-between gap-2 text-xs">
                    <span class="min-w-0 truncate font-semibold text-emerald-300">${escapeHtml(group.store_name)}${groupManualBadge}</span>
                    <span class="tabular-nums shrink-0 font-bold text-slate-100">${formatBrl(resolveLandedTotal(group, "store_subtotal"))}</span>
                </div>
                ${renderBranchLocationMeta(group)}
                ${renderFeeBreakdown(group, simMode, "store_subtotal")}
                ${renderMinOrderBadge(group)}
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
        `;
        })
        .join("");

    const splitLoopHtml =
        split &&
        split.total_route_km !== null &&
        split.total_route_km !== undefined &&
        split.total_drive_minutes !== null &&
        split.total_drive_minutes !== undefined
            ? `<div class="tabular-nums text-[11px] text-slate-400">Loop: ${Number(split.total_route_km).toFixed(1)} km · ~${Math.round(Number(split.total_drive_minutes))} min</div>`
            : "";

    const splitTotalLabel = simMode === "delivery" ? "Combined delivery total" : "Combined pickup total";
    const splitHtml = `
        <div class="scout-card min-w-0 p-3.5 space-y-2.5 ${sim.recommend_split ? "scout-offer-best" : ""}">
            <div class="flex items-center justify-between gap-2">
                <span class="text-xs font-semibold uppercase tracking-wider text-emerald-400">Optimal Split-Cart</span>
                <span class="scout-badge scout-badge-instore">${split.store_count} store(s) · ${split.covered_count} item(s)</span>
            </div>
            <div class="flex items-baseline justify-between gap-2">
                <div class="space-y-0.5">
                    <span class="text-xs text-slate-300">${splitTotalLabel}</span>
                    ${splitLoopHtml}
                    ${renderFeeBreakdown(split, simMode, "items_subtotal")}
                </div>
                <span class="tabular-nums text-lg font-bold text-emerald-300">${formatBrl(resolveLandedTotal(split, "total_price"))}</span>
            </div>
            <div class="space-y-2">${splitGroupsHtml || '<div class="text-xs text-slate-400">No eligible store offers found.</div>'}</div>
            ${renderMissingList(split.unavailable_items, "Unavailable at all stores")}
        </div>
    `;

    const detourMinutes = sim.extra_detour_minutes ?? split?.extra_detour_minutes ?? null;
    const detourKm = sim.extra_detour_km ?? split?.extra_detour_km ?? null;
    const detourCost = sim.extra_detour_cost ?? split?.extra_detour_cost ?? null;
    const detourKmSuffix =
        detourKm !== null && detourKm !== undefined ? ` (+${Number(detourKm).toFixed(1)} km)` : "";
    const detourCostSuffix =
        detourCost !== null && detourCost !== undefined && Number(detourCost) > 0
            ? ` (${formatBrl(detourCost)})`
            : "";
    const detourHtml =
        simMode !== "delivery" &&
        split &&
        split.store_count > 1 &&
        detourMinutes !== null &&
        detourMinutes !== undefined
            ? `<span class="tabular-nums font-medium">+${Number(detourMinutes)} min detour${detourKmSuffix}${detourCostSuffix}</span>`
            : "";

    resultsEl.innerHTML = `
        <div class="space-y-3">
            <div class="rounded-lg border px-3.5 py-2.5 text-xs ${bannerTone}">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex flex-wrap items-center gap-2">
                        <span class="font-semibold tabular-nums">${savingsText}</span>
                        ${detourHtml}
                    </div>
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
    renderChecklist();
}

function renderBranchLocationMeta(branch) {
    if (!branch) return "";
    const branchName = branch.pickup_branch_name || "";
    const neighborhood = branch.branch_neighborhood || "";
    const address = branch.branch_address || "";
    const directionsHref = safeHttpUrl(branch.directions_url);
    const mapsHref = safeHttpUrl(branch.maps_url);
    const navHref = directionsHref || mapsHref;
    const navLabel = directionsHref ? "Directions" : "Maps";
    const locationText = [branchName, neighborhood].filter(Boolean).join(" · ");
    const travelText = formatTravelMeta(branch);
    if (!locationText && !travelText && !navHref) {
        return "";
    }
    const travelHtml = travelText
        ? `<span class="tabular-nums shrink-0 text-slate-300">${escapeHtml(travelText)}</span>`
        : "";
    const navHtml = navHref
        ? `<a href="${escapeHtml(navHref)}" target="_blank" rel="noopener noreferrer" class="inline-flex shrink-0 items-center gap-1 text-sky-400 hover:text-sky-300 hover:underline" title="${escapeHtml(address || (directionsHref ? "Open driving directions in Google Maps" : "Open branch in Google Maps"))}"><i data-lucide="map-pin" class="h-3 w-3"></i><span>${navLabel}</span></a>`
        : "";
    const rightMetaHtml =
        travelHtml || navHtml
            ? `<span class="inline-flex shrink-0 items-center gap-2">${travelHtml}${navHtml}</span>`
            : "";
    return `
        <div class="min-w-0 flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <span class="min-w-0 truncate" title="${escapeHtml(address || locationText)}">${escapeHtml(locationText || "Pickup branch")}</span>
            ${rightMetaHtml}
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
