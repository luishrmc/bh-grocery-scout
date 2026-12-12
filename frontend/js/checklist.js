/**
 * Mobile-friendly In-Store Shopping Checklist grouped by Store -> Aisle Category (S1C-7).
 */

import {
    AISLE_CATEGORIES,
    escapeHtml,
    formatBrl,
    formatTravelMeta,
    getState,
    loadChecklistChecks,
    refreshIcons,
    safeHttpUrl,
    saveChecklistChecks,
    setState,
} from "./state.js";

const AISLE_ORDER = new Map(AISLE_CATEGORIES.map((cat, idx) => [cat, idx]));
const boundChecklistEls = new WeakSet();

function roundBrl(value) {
    return Math.round((Number(value) || 0) * 100) / 100;
}

function compareAisles(a, b) {
    if (a === b) return 0;
    if (a === "Uncategorized") return 1;
    if (b === "Uncategorized") return -1;
    const idxA = AISLE_ORDER.has(a) ? AISLE_ORDER.get(a) : Number.MAX_SAFE_INTEGER;
    const idxB = AISLE_ORDER.has(b) ? AISLE_ORDER.get(b) : Number.MAX_SAFE_INTEGER;
    if (idxA !== idxB) return idxA - idxB;
    return a.localeCompare(b, "pt-BR");
}

/**
 * Group Split-Cart store assignments into Store -> canonical Aisle Category buckets.
 * @param {object | null} simulation
 * @param {Array<object>} [compareProducts]
 * @returns {Array<object>}
 */
export function buildChecklistGroups(simulation, compareProducts = []) {
    const rawGroups = simulation?.optimal_split?.store_groups;
    if (!Array.isArray(rawGroups) || rawGroups.length === 0) {
        return [];
    }

    const productCategoryById = new Map();
    for (const prod of compareProducts || []) {
        if (prod && prod.product_id !== undefined && prod.product_id !== null) {
            productCategoryById.set(Number(prod.product_id), prod.category || "");
        }
    }

    const builtGroups = [];
    for (const group of rawGroups) {
        if (!group || !Array.isArray(group.items) || group.items.length === 0) {
            continue;
        }

        const storeSlug = group.store_slug || "";
        const aisleBuckets = new Map();

        for (const line of group.items) {
            if (!line) continue;
            const fallbackCat = productCategoryById.get(Number(line.product_id)) || "";
            const category = String(line.category || fallbackCat || "").trim() || "Uncategorized";
            const itemKey = `${storeSlug}:${line.sku_link_id || line.product_id}`;
            const entry = {
                key: itemKey,
                store_slug: storeSlug,
                product_id: line.product_id,
                sku_link_id: line.sku_link_id ?? null,
                product_name: line.product_name || `Product #${line.product_id}`,
                sku_title: line.title || "",
                quantity: Number(line.quantity || 1),
                unit_price_paid: Number(line.unit_price_paid || 0),
                line_subtotal: roundBrl(line.line_subtotal),
                wholesale_applied: Boolean(line.wholesale_applied),
                wholesale_min_qty: line.wholesale_min_qty ?? null,
                category,
            };

            if (!aisleBuckets.has(category)) {
                aisleBuckets.set(category, []);
            }
            aisleBuckets.get(category).push(entry);
        }

        const aisles = Array.from(aisleBuckets.entries())
            .sort(([catA], [catB]) => compareAisles(catA, catB))
            .map(([category, items]) => ({
                category,
                items,
                subtotal: roundBrl(items.reduce((acc, item) => acc + item.line_subtotal, 0)),
            }));

        if (aisles.length === 0) continue;

        const directionsUrl = safeHttpUrl(group.directions_url);
        const mapsUrl = safeHttpUrl(group.maps_url);
        const navUrl = directionsUrl || mapsUrl;
        const navLabel = directionsUrl ? "Directions" : "Maps";

        builtGroups.push({
            store_slug: storeSlug,
            store_name: group.store_name || storeSlug || "Store",
            source_type: group.source_type || "vtex",
            pickup_branch_name: group.pickup_branch_name || "",
            branch_neighborhood: group.branch_neighborhood || "",
            branch_address: group.branch_address || "",
            distance_km: group.distance_km ?? null,
            drive_minutes: group.drive_minutes ?? null,
            travel_meta: formatTravelMeta(group),
            directions_url: directionsUrl,
            maps_url: mapsUrl,
            nav_url: navUrl,
            nav_label: navLabel,
            store_subtotal: roundBrl(group.store_subtotal),
            aisles,
        });
    }

    return builtGroups;
}

/**
 * Compute checked vs. remaining item counts and BRL subtotals across checklist groups.
 * @param {Array<object>} groups
 * @param {Record<string, boolean>} [checkedKeys]
 */
export function computeChecklistStats(groups, checkedKeys = {}) {
    let totalCount = 0;
    let checkedCount = 0;
    let remainingCount = 0;
    let totalSubtotal = 0;
    let checkedSubtotal = 0;
    let remainingSubtotal = 0;

    for (const group of groups || []) {
        for (const aisle of group.aisles || []) {
            for (const item of aisle.items || []) {
                const sub = Number(item.line_subtotal || 0);
                totalCount += 1;
                totalSubtotal += sub;
                if (checkedKeys?.[item.key]) {
                    checkedCount += 1;
                    checkedSubtotal += sub;
                } else {
                    remainingCount += 1;
                    remainingSubtotal += sub;
                }
            }
        }
    }

    return {
        totalCount,
        checkedCount,
        remainingCount,
        totalSubtotal: roundBrl(totalSubtotal),
        checkedSubtotal: roundBrl(checkedSubtotal),
        remainingSubtotal: roundBrl(remainingSubtotal),
    };
}

export function toggleChecklistItem(key) {
    if (!key) return;
    const current = { ...(getState().checklist?.checkedKeys || {}) };
    if (current[key]) {
        delete current[key];
    } else {
        current[key] = true;
    }
    saveChecklistChecks(current);
    setState((s) => {
        s.checklist.checkedKeys = current;
    });
    renderChecklist();
}

export function clearChecklistChecks() {
    const empty = {};
    saveChecklistChecks(empty);
    setState((s) => {
        s.checklist.checkedKeys = empty;
    });
    renderChecklist();
}

export function renderChecklist() {
    const groupsEl = document.getElementById("checklist-groups");
    const countersEl = document.getElementById("checklist-counters");
    const emptyEl = document.getElementById("checklist-empty");
    if (!groupsEl) return;

    const { cart, compare, checklist } = getState();
    const groups = buildChecklistGroups(cart.simulation, compare.products || []);
    const checkedKeys = checklist?.checkedKeys || {};
    const stats = computeChecklistStats(groups, checkedKeys);

    if (countersEl) {
        countersEl.textContent =
            stats.totalCount > 0
                ? `Checked: ${stats.checkedCount}/${stats.totalCount} (${formatBrl(stats.checkedSubtotal)}) · Remaining: ${stats.remainingCount} (${formatBrl(stats.remainingSubtotal)})`
                : "Checked: 0/0 (R$ 0,00) · Remaining: 0 (R$ 0,00)";
    }

    if (groups.length === 0) {
        groupsEl.innerHTML = "";
        emptyEl?.classList?.remove("hidden");
        return;
    }

    emptyEl?.classList?.add("hidden");

    groupsEl.innerHTML = groups
        .map((group) => {
            const manualBadge =
                group.source_type === "manual"
                    ? '<span class="scout-badge scout-badge-manual ml-1.5">Manual</span>'
                    : "";
            const addressLabel = group.branch_address || group.pickup_branch_name || "";
            const branchTitle =
                group.pickup_branch_name &&
                group.branch_address &&
                group.pickup_branch_name !== group.branch_address
                    ? `${group.pickup_branch_name} — ${group.branch_address}`
                    : addressLabel;
            const travelHtml = group.travel_meta
                ? `<span class="tabular-nums text-[11px] text-slate-400">${escapeHtml(group.travel_meta)}</span>`
                : "";
            const navHtml = group.nav_url
                ? `<a href="${escapeHtml(group.nav_url)}" target="_blank" rel="noopener noreferrer" class="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-sky-400 hover:text-sky-300 hover:underline" title="${escapeHtml(group.branch_address || group.nav_label)}"><i data-lucide="map-pin" class="h-3.5 w-3.5"></i><span>${escapeHtml(group.nav_label)}</span></a>`
                : "";

            const aislesHtml = group.aisles
                .map((aisle) => {
                    const itemsHtml = aisle.items
                        .map((item) => {
                            const isChecked = Boolean(checkedKeys[item.key]);
                            const checkSymbol = isChecked ? "&#10003;" : "";
                            const checkBoxClass = isChecked
                                ? "border-emerald-400 bg-emerald-500/20 text-emerald-300"
                                : "border-slate-600 bg-slate-950/60 text-transparent";
                            const skuTitleHtml = item.sku_title
                                ? `<span class="block truncate text-[11px] text-slate-400">${escapeHtml(item.sku_title)}</span>`
                                : "";
                            const wholesaleBadge = item.wholesale_applied
                                ? `<span class="scout-badge scout-badge-wholesale tabular-nums shrink-0">Bulk ${item.wholesale_min_qty ? `${Number(item.wholesale_min_qty)}+` : ""}</span>`
                                : "";
                            return `
                                <button
                                    type="button"
                                    data-checklist-key="${escapeHtml(item.key)}"
                                    data-checked="${isChecked ? "true" : "false"}"
                                    aria-pressed="${isChecked ? "true" : "false"}"
                                    class="scout-checklist-item min-h-[48px] flex w-full items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/75 px-3 py-2.5 text-left"
                                >
                                    <span class="flex min-w-0 flex-1 items-center gap-3">
                                        <span aria-hidden="true" class="flex h-6 w-6 shrink-0 items-center justify-center rounded-md border text-xs font-bold ${checkBoxClass}">${checkSymbol}</span>
                                        <span class="min-w-0 flex-1">
                                            <span class="scout-checklist-title block truncate text-sm font-medium text-slate-100">${Number(item.quantity)}x ${escapeHtml(item.product_name)}</span>
                                            ${skuTitleHtml}
                                        </span>
                                    </span>
                                    <span class="flex shrink-0 items-center gap-2">
                                        ${wholesaleBadge}
                                        <span class="tabular-nums text-sm font-semibold text-slate-100">${formatBrl(item.line_subtotal)}</span>
                                    </span>
                                </button>
                            `;
                        })
                        .join("");

                    return `
                        <div class="space-y-2" data-checklist-aisle="${escapeHtml(aisle.category)}">
                            <div class="flex items-center justify-between gap-2">
                                <span class="scout-badge scout-badge-aisle">${escapeHtml(aisle.category)}</span>
                                <span class="tabular-nums text-[11px] text-slate-400">${aisle.items.length} item(s) · ${formatBrl(aisle.subtotal)}</span>
                            </div>
                            <div class="space-y-1.5">
                                ${itemsHtml}
                            </div>
                        </div>
                    `;
                })
                .join("");

            return `
                <div class="scout-card space-y-3 p-3.5" data-checklist-store="${escapeHtml(group.store_slug)}">
                    <div class="flex flex-wrap items-start justify-between gap-2 border-b border-slate-800 pb-2.5">
                        <div class="min-w-0 flex-1 space-y-1">
                            <div class="flex flex-wrap items-center gap-1.5">
                                <h3 class="text-sm font-semibold text-emerald-300">${escapeHtml(group.store_name)}</h3>
                                ${manualBadge}
                            </div>
                            ${branchTitle ? `<div class="truncate text-xs text-slate-300">${escapeHtml(branchTitle)}</div>` : ""}
                            <div class="flex flex-wrap items-center gap-3">
                                ${travelHtml}
                                ${navHtml}
                            </div>
                        </div>
                        <div class="tabular-nums shrink-0 text-right">
                            <div class="text-[11px] uppercase tracking-wider text-slate-400">Store Subtotal</div>
                            <div class="text-base font-bold text-slate-100">${formatBrl(group.store_subtotal)}</div>
                        </div>
                    </div>
                    <div class="space-y-3">
                        ${aislesHtml}
                    </div>
                </div>
            `;
        })
        .join("");

    refreshIcons();
}

export function initChecklist() {
    loadChecklistChecks();
    const groupsEl = document.getElementById("checklist-groups");
    const clearBtn = document.getElementById("checklist-clear-checks-btn");

    if (groupsEl && !boundChecklistEls.has(groupsEl)) {
        boundChecklistEls.add(groupsEl);
        groupsEl.addEventListener("click", (event) => {
            const btn = event.target?.closest?.("button[data-checklist-key]");
            if (!btn) return;
            const key = btn.dataset?.checklistKey || btn.getAttribute?.("data-checklist-key") || "";
            if (key) {
                toggleChecklistItem(key);
            }
        });
    }

    if (clearBtn && !boundChecklistEls.has(clearBtn)) {
        boundChecklistEls.add(clearBtn);
        clearBtn.addEventListener("click", () => {
            clearChecklistChecks();
        });
    }

    renderChecklist();
}
