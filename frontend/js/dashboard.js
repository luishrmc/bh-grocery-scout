/**
 * Dashboard entrypoint: hydrates state, renders watchlist comparison table,
 * and coordinates search, charts, split-cart, CEP sessions, and scrape runs.
 */

import {
    createManualStore,
    deleteWatchlistProduct,
    getHealth,
    getSessions,
    getSettings,
    getStores,
    getWatchlistCompare,
    logManualPrice,
    triggerScrape,
    updateGroceryListItem,
    updateSession,
    updateSettings,
    updateStoreRules,
    updateWatchlistProduct,
} from "./api.js";
import { addAllWatchlistToCart, adjustCartQuantity, initCart, renderCart, runCartSimulation } from "./cart.js";
import { initCharts, loadProductHistory } from "./charts.js";
import { initChecklist, renderChecklist } from "./checklist.js";
import { initGroceryList, refreshGroceryList, renderGroceryList } from "./grocery-list.js";
import { initSearch, renderLinkingHint, renderSearchResults, renderStorePills, runSearch } from "./search.js";
import {
    AISLE_CATEGORIES,
    escapeHtml,
    formatBrl,
    formatHomeOriginLabel,
    formatTravelMeta,
    formatUnitPrice,
    getState,
    localTodayIso,
    normalizeCep,
    refreshIcons,
    renderShelfBadge,
    safeHttpUrl,
    setState,
} from "./state.js";
import {
    attachSelectContainer,
    closeAllSelects,
    getSelectValue,
    initSelectDelegation,
    mountSelect,
    renderSelectHtml,
} from "./ui-select.js";

let toastTimer = null;
let manualPriceContext = null;
const boundDocuments = new WeakSet();
const boundDashboardEls = new WeakSet();

function showToast(message, tone = "ok") {
    const banner = document.getElementById("status-banner");
    if (!banner) return;
    if (toastTimer) {
        clearTimeout(toastTimer);
    }

    const toneClasses = {
        ok: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
        info: "border-sky-500/40 bg-sky-500/10 text-sky-200",
        warn: "border-amber-500/40 bg-amber-500/10 text-amber-200",
        error: "border-rose-500/40 bg-rose-500/10 text-rose-200",
    };

    banner.className = `rounded-lg border px-4 py-2.5 text-sm ${toneClasses[tone] || toneClasses.ok}`;
    banner.textContent = message;
    banner.classList.remove("hidden");

    toastTimer = setTimeout(() => {
        banner.classList.add("hidden");
    }, 5000);
}

async function refreshCompare({ reSimulateCart = true } = {}) {
    setState((s) => {
        s.compare.loading = true;
        s.compare.error = null;
    });

    try {
        const data = await getWatchlistCompare(30);
        setState((s) => {
            s.compare.loading = false;
            s.compare.asOfDate = data.as_of_date;
            s.compare.windowDays = data.window_days;
            s.compare.stores = data.stores || [];
            s.compare.products = data.products || [];
            if (s.stores.length === 0 && Array.isArray(data.stores)) {
                s.stores = data.stores;
            }
        });
    } catch (err) {
        setState((s) => {
            s.compare.loading = false;
            s.compare.error = err.message;
        });
        showToast(`Failed to load watchlist comparison: ${err.message}`, "error");
    }

    renderSearchSubtitle();
    renderStorePills();
    renderCompareTable();
    renderSearchResults();
    renderGroceryList();
    if (reSimulateCart) {
        await runCartSimulation();
    } else {
        renderCart();
    }
}

function renderSearchSubtitle() {
    const subtitle = document.getElementById("search-subtitle");
    if (!subtitle) return;
    const { stores, compare } = getState();
    const rawStores = stores.length > 0 ? stores : compare.stores || [];
    const activeStores = rawStores.filter((store) => store.source_type !== "manual");
    if (activeStores.length === 0) return;
    const names = activeStores.map((store) => store.name).join(", ");
    subtitle.textContent = `Query ${names} pickup-in-point inventory and pin SKUs to your watchlist.`;
}

function updateHomeOriginLabel() {
    const labelEl = document.getElementById("home-origin-label");
    if (!labelEl) return;
    labelEl.textContent = formatHomeOriginLabel(getState().settings?.home_address);
}

export function renderSessionBadges() {
    const container = document.getElementById("session-badges");
    if (!container) return;
    const { stores, sessions, cep } = getState();
    const sessionBySlug = new Map(sessions.map((s) => [s.store_slug, s]));

    container.innerHTML = stores
        .map((store) => {
            const sess = sessionBySlug.get(store.slug);
            const isManual = store.source_type === "manual" || sess?.source_type === "manual";
            const branchName = sess?.pickup_branch_name || "";
            const neighborhood = sess?.branch_neighborhood || "";
            const fallbackCep = sess?.cep || cep || "31270110";
            const label = branchName
                ? neighborhood
                    ? `${branchName} · ${neighborhood}`
                    : branchName
                : neighborhood || `CEP ${fallbackCep}`;
            const titleText = [`${store.name}: ${label}`, sess?.branch_address].filter(Boolean).join(" — ");
            const manualBadge = isManual ? '<span class="scout-badge scout-badge-manual">Manual</span>' : "";
            const travelText = formatTravelMeta(sess);
            const travelHtml = travelText
                ? `<span class="tabular-nums shrink-0 text-slate-400">${escapeHtml(travelText)}</span>`
                : "";
            const directionsHref = safeHttpUrl(sess?.directions_url);
            const mapsHref = safeHttpUrl(sess?.maps_url);
            const navHref = directionsHref || mapsHref;
            const navLabel = directionsHref ? "Directions" : "Maps";
            const mapsHtml = navHref
                ? `<a href="${escapeHtml(navHref)}" target="_blank" rel="noopener noreferrer" class="inline-flex shrink-0 items-center gap-0.5 text-sky-400 hover:text-sky-300 hover:underline" title="${escapeHtml(sess?.branch_address || (directionsHref ? "Open driving directions in Google Maps" : "Open branch in Google Maps"))}" aria-label="Open ${escapeHtml(store.name)} pickup branch in Google Maps"><i data-lucide="map-pin" class="h-3 w-3"></i><span>${navLabel}</span></a>`
                : "";
            return `<span class="inline-flex max-w-[380px] min-w-0 items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900/70 px-2.5 py-1 text-slate-300" title="${escapeHtml(titleText)}">${manualBadge}<strong class="shrink-0 text-slate-100">${escapeHtml(store.name)}:</strong> <span class="min-w-0 truncate">${escapeHtml(label)}</span>${travelHtml}${mapsHtml}</span>`;
        })
        .join("");
    refreshIcons();
}

async function refreshSessions() {
    try {
        const sessions = await getSessions();
        if (Array.isArray(sessions)) {
            setState((s) => {
                s.sessions = sessions;
            });
            renderSessionBadges();
        }
    } catch {
        // Non-fatal: keep existing session badges
    }
}

function pickBestOffer(current, candidate) {
    if (!current) return candidate;
    const candInStock = Boolean(candidate.in_stock);
    const currInStock = Boolean(current.in_stock);
    if (candInStock !== currInStock) {
        return candInStock ? candidate : current;
    }
    if (candidate.is_cheapest_offer && !current.is_cheapest_offer) {
        return candidate;
    }
    if (
        candidate.price !== null &&
        candidate.price !== undefined &&
        (current.price === null || current.price === undefined || Number(candidate.price) < Number(current.price))
    ) {
        return candidate;
    }
    return current;
}

export function renderCompareTable() {
    const thead = document.getElementById("compare-thead");
    const tbody = document.getElementById("compare-tbody");
    const emptyEl = document.getElementById("compare-empty");
    const subtitle = document.getElementById("compare-subtitle");
    if (!thead || !tbody || !emptyEl) return;

    const { compare, stores: healthStores } = getState();
    const columns = compare.stores.length > 0 ? compare.stores : healthStores;

    if (subtitle && compare.asOfDate) {
        subtitle.textContent = `As of ${compare.asOfDate} · ${compare.windowDays}-day low tracking & normalized unit prices`;
    }

    thead.innerHTML = `
        <tr>
            <th class="min-w-[190px] py-2.5 pr-4 font-semibold">Product</th>
            ${columns
                .map((store) => {
                    const manualColBadge =
                        store.source_type === "manual"
                            ? '<span class="scout-badge scout-badge-manual ml-1">Manual</span>'
                            : "";
                    return `<th class="min-w-[165px] py-2.5 px-3 font-semibold">${escapeHtml(store.name)}${manualColBadge}</th>`;
                })
                .join("")}
            <th class="py-2.5 pl-3 text-right font-semibold whitespace-nowrap">Actions</th>
        </tr>
    `;

    if (compare.products.length === 0) {
        tbody.innerHTML = "";
        emptyEl.classList.remove("hidden");
        return;
    }

    emptyEl.classList.add("hidden");
    tbody.innerHTML = compare.products
        .map((product) => {
            const offersBySlug = new Map();
            for (const offer of product.offers || []) {
                const best = pickBestOffer(offersBySlug.get(offer.store_slug), offer);
                offersBySlug.set(offer.store_slug, best);
            }

            const storeCells = columns
                .map((store) => renderOfferCell(offersBySlug.get(store.slug), product, store))
                .join("");

            const categoryOptions = [
                { value: "", label: "Aisle: Uncategorized" },
                ...AISLE_CATEGORIES.map((cat) => ({ value: cat, label: cat })),
            ];
            const categoryBadge = product.category
                ? `<span class="scout-badge scout-badge-aisle">${escapeHtml(product.category)}</span>`
                : "";
            const packVarianceBadge = product.has_pack_size_variance
                ? '<span class="scout-badge scout-badge-pack-variance">Different Pack Size</span>'
                : "";
            const categorySelectHtml = renderSelectHtml({
                name: `watchlist_category_${product.product_id}`,
                value: product.category || "",
                options: categoryOptions,
                ariaLabel: `Aisle category for ${product.name}`,
                dataAttrs: { "watchlist-category": "true", "product-id": String(product.product_id) },
                className: "mt-1.5 w-44",
                compact: true,
            });

            return `
                <tr data-product-id="${product.product_id}" class="hover:bg-slate-900/40">
                    <td class="py-3 pr-4 align-top">
                        <div class="flex flex-wrap items-center gap-1.5">
                            <span class="font-medium text-slate-100">${escapeHtml(product.name)}</span>
                            ${product.product_is_30d_low ? '<span class="scout-badge scout-badge-low">30d Low</span>' : ""}
                            ${packVarianceBadge}
                            ${categoryBadge}
                        </div>
                        <div class="mt-0.5 text-[11px] text-slate-400">
                            Query: ${escapeHtml(product.target_query)}
                            ${product.best_unit_price !== null ? ` · Best: <span class="tabular-nums text-emerald-300">${formatUnitPrice(product.best_unit_price, product.best_unit_type)}</span>` : ""}
                        </div>
                        ${categorySelectHtml}
                    </td>
                    ${storeCells}
                    <td class="py-3 pl-3 text-right align-top whitespace-nowrap">
                        <div class="inline-flex items-center gap-1.5">
                            <button
                                type="button"
                                data-row-action="trend"
                                data-product-id="${product.product_id}"
                                data-product-name="${escapeHtml(product.name)}"
                                class="scout-btn-secondary inline-flex items-center gap-1 px-2 py-1 text-xs"
                            >
                                <i data-lucide="line-chart" class="h-3.5 w-3.5 text-sky-400"></i>
                                <span>Trend</span>
                            </button>
                            <button
                                type="button"
                                data-row-action="add-cart"
                                data-product-id="${product.product_id}"
                                class="scout-btn-secondary inline-flex items-center gap-1 px-2 py-1 text-xs text-emerald-300"
                            >
                                <i data-lucide="plus" class="h-3.5 w-3.5"></i>
                                <span>Cart</span>
                            </button>
                            <button
                                type="button"
                                data-row-action="delete"
                                data-product-id="${product.product_id}"
                                data-product-name="${escapeHtml(product.name)}"
                                class="scout-btn-secondary inline-flex items-center px-2 py-1 text-xs text-rose-300"
                                title="Remove from watchlist"
                            >
                                <i data-lucide="trash-2" class="h-3.5 w-3.5"></i>
                            </button>
                        </div>
                    </td>
                </tr>
            `;
        })
        .join("");

    refreshIcons();
}

function renderOfferCell(offer, product = null, store = null) {
    const isManual = (offer?.source_type || store?.source_type) === "manual";
    const storeSlug = offer?.store_slug || store?.slug || "";
    const productId = product?.product_id ?? "";

    if (!offer) {
        if (isManual) {
            return `
                <td class="px-3 py-3 align-top text-xs text-slate-500">
                    <div class="flex flex-col items-start gap-1.5">
                        <span>Not logged</span>
                        <button
                            type="button"
                            data-manual-price-trigger="true"
                            data-store-slug="${escapeHtml(storeSlug)}"
                            data-product-id="${escapeHtml(String(productId))}"
                            class="scout-btn-secondary inline-flex items-center gap-1 px-2 py-0.5 text-[11px] text-sky-300"
                        >+ Log Price</button>
                    </div>
                </td>
            `;
        }
        return '<td class="px-3 py-3 align-top text-xs text-slate-500">Not linked</td>';
    }

    const bestClass = offer.is_cheapest_offer ? "scout-offer-best rounded-md" : "";
    const href = safeHttpUrl(offer.public_url);
    const linkHtml = href
        ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" class="text-[11px] text-sky-400 hover:underline">Open store SKU</a>`
        : `<span class="text-[11px] text-slate-500">SKU ${escapeHtml(offer.sku_id)}</span>`;

    const wholesaleHtml =
        offer.wholesale_price !== null && offer.wholesale_min_qty
            ? `<div><span class="scout-badge scout-badge-wholesale tabular-nums">Bulk ${Number(offer.wholesale_min_qty)}+ ${formatBrl(offer.wholesale_price)}</span></div>`
            : "";

    const lowBadge = offer.is_30d_low ? '<span class="scout-badge scout-badge-low">30d Low</span>' : "";
    const inStockUnitCount = (product?.offers || []).filter(
        (o) => o?.in_stock && o?.unit_price !== null && o?.unit_price !== undefined
    ).length;
    const isBestUnitValue = Boolean(
        offer.in_stock &&
            (offer.is_best_unit_value ||
                (product?.best_unit_value_store_slug &&
                    offer.store_slug === product.best_unit_value_store_slug &&
                    offer.unit_price !== null &&
                    offer.unit_price !== undefined))
    );
    const bestUnitBadge =
        isBestUnitValue && (Boolean(product?.has_pack_size_variance) || inStockUnitCount >= 2)
            ? '<span class="scout-badge scout-badge-unit-value">Best Unit Value</span>'
            : "";
    const manualBadge = isManual ? '<span class="scout-badge scout-badge-manual">Manual</span>' : "";
    let freshnessHtml = "";
    if (isManual && offer.price_age_days !== null && offer.price_age_days !== undefined) {
        const ageDays = Number(offer.price_age_days);
        if (ageDays > 14) {
            freshnessHtml = `<span class="scout-badge scout-badge-stale tabular-nums">Stale (${ageDays}d)</span>`;
        } else {
            const ageText = ageDays === 0 ? "Updated today" : `Updated ${ageDays}d ago`;
            freshnessHtml = `<span class="tabular-nums text-[11px] text-slate-400">${ageText}</span>`;
        }
    }

    const deltaText =
        !offer.is_30d_low && offer.delta_from_30d_low_pct !== null && offer.delta_from_30d_low_pct > 0
            ? `<span class="tabular-nums text-[11px] text-slate-400">+${Number(offer.delta_from_30d_low_pct).toFixed(1)}% vs 30d low</span>`
            : "";

    const editBtnHtml = isManual
        ? `<button
            type="button"
            data-manual-price-trigger="true"
            data-store-slug="${escapeHtml(storeSlug)}"
            data-product-id="${escapeHtml(String(productId))}"
            data-sku-id="${escapeHtml(offer.sku_id || "")}"
            data-title="${escapeHtml(offer.title || "")}"
            data-price="${offer.price !== null && offer.price !== undefined ? escapeHtml(String(offer.price)) : ""}"
            data-wholesale-price="${offer.wholesale_price !== null && offer.wholesale_price !== undefined ? escapeHtml(String(offer.wholesale_price)) : ""}"
            data-wholesale-min-qty="${offer.wholesale_min_qty !== null && offer.wholesale_min_qty !== undefined ? escapeHtml(String(offer.wholesale_min_qty)) : ""}"
            data-latest-scraped-date="${escapeHtml(offer.latest_scraped_date || "")}"
            class="scout-btn-secondary px-2 py-0.5 text-[11px] text-sky-300"
        >Edit</button>`
        : "";

    return `
        <td class="px-3 py-3 align-top">
            <div class="space-y-1 p-2 ${bestClass}">
                <div class="flex flex-wrap items-center gap-1.5">
                    <span class="tabular-nums text-sm font-bold text-slate-50">${formatBrl(offer.price)}</span>
                    <span class="tabular-nums text-xs text-slate-300">${formatUnitPrice(offer.unit_price, offer.unit_type)}</span>
                </div>
                <div class="flex flex-wrap items-center gap-1">
                    ${renderShelfBadge(offer)}
                    ${lowBadge}
                    ${bestUnitBadge}
                    ${manualBadge}
                    ${freshnessHtml}
                </div>
                ${wholesaleHtml}
                ${deltaText}
                <div class="flex flex-wrap items-center justify-between gap-2">${linkHtml}${editBtnHtml}</div>
            </div>
        </td>
    `;
}

function closeModal(modalEl) {
    if (!modalEl) return;
    modalEl.classList?.add("hidden");
    const modalId = modalEl.id || modalEl.getAttribute?.("id");
    if (modalId === "manual-price-modal") {
        manualPriceContext = null;
    }
    closeAllSelects();
}

function closeAllModals() {
    for (const id of ["home-settings-modal", "manual-store-modal", "manual-price-modal", "store-rules-modal"]) {
        const modal = document.getElementById(id);
        if (modal && !modal.classList?.contains("hidden")) {
            closeModal(modal);
        }
    }
}

function getAllStoresWithRules() {
    const { stores, compare, sessions } = getState();
    const bySlug = new Map();

    const mergeStore = (entry, slugKey = "slug", nameKey = "name") => {
        const slug = entry?.[slugKey];
        if (!slug) return;
        const existing = bySlug.get(slug) || {
            slug,
            name: entry?.[nameKey] || slug,
            min_order_pickup: 0,
            min_order_delivery: 0,
            base_delivery_fee: null,
            free_delivery_above: null,
        };
        bySlug.set(slug, {
            ...existing,
            slug,
            name: entry?.[nameKey] || existing.name || slug,
            min_order_pickup:
                entry?.min_order_pickup !== undefined && entry?.min_order_pickup !== null
                    ? Number(entry.min_order_pickup)
                    : existing.min_order_pickup,
            min_order_delivery:
                entry?.min_order_delivery !== undefined && entry?.min_order_delivery !== null
                    ? Number(entry.min_order_delivery)
                    : existing.min_order_delivery,
            base_delivery_fee:
                entry?.base_delivery_fee !== undefined ? entry.base_delivery_fee : existing.base_delivery_fee,
            free_delivery_above:
                entry?.free_delivery_above !== undefined ? entry.free_delivery_above : existing.free_delivery_above,
        });
    };

    for (const st of compare.stores || []) mergeStore(st, "slug", "name");
    for (const sess of sessions || []) mergeStore(sess, "store_slug", "store_name");
    for (const st of stores || []) mergeStore(st, "slug", "name");

    return Array.from(bySlug.values());
}

function populateStoreRulesFields(storeSlug) {
    const storesList = getAllStoresWithRules();
    const matched = storesList.find((st) => st.slug === storeSlug) || null;
    const minPickupInput = document.getElementById("store-rules-min-pickup");
    const minDeliveryInput = document.getElementById("store-rules-min-delivery");
    const baseDeliveryInput = document.getElementById("store-rules-base-delivery");
    const freeAboveInput = document.getElementById("store-rules-free-above");

    if (minPickupInput) {
        minPickupInput.value = Number(matched?.min_order_pickup ?? 0).toFixed(2);
    }
    if (minDeliveryInput) {
        minDeliveryInput.value = Number(matched?.min_order_delivery ?? 0).toFixed(2);
    }
    if (baseDeliveryInput) {
        baseDeliveryInput.value =
            matched?.base_delivery_fee !== null && matched?.base_delivery_fee !== undefined
                ? Number(matched.base_delivery_fee).toFixed(2)
                : "";
    }
    if (freeAboveInput) {
        freeAboveInput.value =
            matched?.free_delivery_above !== null && matched?.free_delivery_above !== undefined
                ? Number(matched.free_delivery_above).toFixed(2)
                : "";
    }
}

function syncStoreRulesInState(updatedStore) {
    if (!updatedStore || !updatedStore.slug) return;
    setState((s) => {
        const applyPatch = (item, slugKey = "slug") => {
            if (!item || item[slugKey] !== updatedStore.slug) return item;
            return {
                ...item,
                min_order_pickup: updatedStore.min_order_pickup,
                min_order_delivery: updatedStore.min_order_delivery,
                base_delivery_fee: updatedStore.base_delivery_fee,
                free_delivery_above: updatedStore.free_delivery_above,
            };
        };
        const existsInStores = (s.stores || []).some((st) => st.slug === updatedStore.slug);
        s.stores = existsInStores
            ? s.stores.map((st) => applyPatch(st, "slug"))
            : [...(s.stores || []), updatedStore];
        s.compare.stores = (s.compare.stores || []).map((st) => applyPatch(st, "slug"));
        s.sessions = (s.sessions || []).map((sess) => applyPatch(sess, "store_slug"));
    });
}

export function openStoreRulesModal(storeSlug = "") {
    const modal = document.getElementById("store-rules-modal");
    if (!modal) return;
    const storesList = getAllStoresWithRules();
    const requested = storeSlug && storesList.some((st) => st.slug === storeSlug) ? storeSlug : "";
    const defaultSlug = requested || (storesList[0]?.slug ?? "");

    const storeContainer = document.getElementById("store-rules-store-container");
    if (storeContainer) {
        mountSelect(
            storeContainer,
            {
                id: "store-rules-store-select",
                name: "store_slug",
                value: defaultSlug,
                options:
                    storesList.length > 0
                        ? storesList.map((st) => ({ value: st.slug, label: st.name || st.slug }))
                        : [{ value: "", label: "No stores available" }],
                ariaLabel: "Select store for fee rules",
                disabled: storesList.length === 0,
                compact: true,
            },
            ({ value }) => {
                populateStoreRulesFields(value);
            }
        );
    }

    populateStoreRulesFields(defaultSlug);
    modal.removeAttribute?.("hidden");
    modal.classList?.remove("hidden");
}

function getManualStores() {
    const { stores, compare, sessions } = getState();
    const bySlug = new Map();
    for (const st of [...(stores || []), ...(compare.stores || [])]) {
        if (st?.source_type === "manual" && st.slug) {
            bySlug.set(st.slug, { value: st.slug, label: st.name || st.slug });
        }
    }
    for (const sess of sessions || []) {
        if (sess?.source_type === "manual" && sess.store_slug && !bySlug.has(sess.store_slug)) {
            bySlug.set(sess.store_slug, {
                value: sess.store_slug,
                label: sess.store_name || sess.store_slug,
            });
        }
    }
    return Array.from(bySlug.values());
}

function findExistingOffer(productId, storeSlug) {
    if (!productId || !storeSlug) return null;
    const product = (getState().compare.products || []).find(
        (p) => Number(p.product_id) === Number(productId)
    );
    if (!product) return null;
    return (product.offers || []).find((o) => o.store_slug === storeSlug) || null;
}

function syncManualPriceNewProductVisibility(productValue) {
    const wrap = document.getElementById("manual-price-product-name-wrap");
    if (!wrap) return;
    if (productValue) {
        wrap.classList?.add("hidden");
    } else {
        wrap.classList?.remove("hidden");
    }
}

export function openHomeSettingsModal() {
    const modal = document.getElementById("home-settings-modal");
    if (!modal) return;
    const { settings, cep } = getState();
    const addrInput = document.getElementById("home-address-input");
    const cepInput = document.getElementById("home-cep-input");
    const latInput = document.getElementById("home-lat-input");
    const lngInput = document.getElementById("home-lng-input");
    const transportInput = document.getElementById("home-transport-cost-input");

    if (addrInput) addrInput.value = settings?.home_address || "";
    if (cepInput) cepInput.value = settings?.cep || cep || "31270110";
    if (latInput) latInput.value = settings?.home_lat !== undefined && settings?.home_lat !== null ? String(settings.home_lat) : "";
    if (lngInput) lngInput.value = settings?.home_lng !== undefined && settings?.home_lng !== null ? String(settings.home_lng) : "";
    if (transportInput) {
        const rate = settings?.transport_cost_per_km ?? 1.2;
        transportInput.value = Number.isFinite(Number(rate)) ? Number(rate).toFixed(2) : "1.20";
    }

    modal.classList?.remove("hidden");
}

export function openManualStoreModal() {
    const modal = document.getElementById("manual-store-modal");
    if (!modal) return;
    const { settings, cep } = getState();
    const fieldDefaults = {
        "manual-store-name": "",
        "manual-store-branch": "",
        "manual-store-address": "",
        "manual-store-neighborhood": "",
        "manual-store-cep": settings?.cep || cep || "31270110",
        "manual-store-lat": "",
        "manual-store-lng": "",
    };
    for (const [id, val] of Object.entries(fieldDefaults)) {
        const el = document.getElementById(id);
        if (el) el.value = val;
    }
    modal.classList?.remove("hidden");
}

export function openManualPriceModal(preset = {}) {
    const modal = document.getElementById("manual-price-modal");
    if (!modal) return;

    const { compare } = getState();
    const manualStores = getManualStores();
    const requestedSlug = preset.storeSlug || "";
    if (requestedSlug && !manualStores.some((s) => s.value === requestedSlug)) {
        manualStores.push({ value: requestedSlug, label: requestedSlug });
    }
    const defaultStoreSlug = requestedSlug || (manualStores[0]?.value ?? "");

    const products = compare.products || [];
    const requestedProductId = preset.productId ? String(preset.productId) : "";
    const productOptions = [
        { value: "", label: "+ New watchlist product" },
        ...products.map((p) => ({ value: String(p.product_id), label: p.name })),
    ];
    const matchedProduct = products.find((p) => String(p.product_id) === requestedProductId) || null;
    if (requestedProductId && !matchedProduct) {
        productOptions.push({ value: requestedProductId, label: `Product #${requestedProductId}` });
    }

    const storeContainer = document.getElementById("manual-price-store-container");
    const productContainer = document.getElementById("manual-price-product-container");
    const categoryContainer = document.getElementById("manual-price-category-container");
    const unitTypeContainer = document.getElementById("manual-price-unit-type-container");

    if (storeContainer) {
        mountSelect(
            storeContainer,
            {
                id: "manual-price-store-select",
                name: "store_slug",
                value: defaultStoreSlug,
                options:
                    manualStores.length > 0
                        ? manualStores
                        : [{ value: "", label: "No local market yet" }],
                ariaLabel: "Select manual local market",
                disabled: manualStores.length === 0,
                compact: true,
            },
            ({ value }) => {
                if (manualPriceContext && manualPriceContext.storeSlug !== (value || "")) {
                    manualPriceContext = null;
                }
            }
        );
    }

    if (productContainer) {
        mountSelect(
            productContainer,
            {
                id: "manual-price-product-select",
                name: "product_id",
                value: requestedProductId,
                options: productOptions,
                ariaLabel: "Select watchlist product",
                compact: true,
            },
            ({ value }) => {
                syncManualPriceNewProductVisibility(value);
                if (
                    manualPriceContext &&
                    String(manualPriceContext.productId || "") !== String(value || "")
                ) {
                    manualPriceContext = null;
                }
            }
        );
    }

    if (categoryContainer) {
        mountSelect(
            categoryContainer,
            {
                id: "manual-price-category-select",
                name: "category",
                value: matchedProduct?.category || "",
                options: [
                    { value: "", label: "Aisle: Uncategorized" },
                    ...AISLE_CATEGORIES.map((cat) => ({ value: cat, label: cat })),
                ],
                ariaLabel: "Select aisle category",
                compact: true,
            },
            () => {}
        );
    }

    if (unitTypeContainer) {
        mountSelect(
            unitTypeContainer,
            {
                id: "manual-price-unit-type-select",
                name: "unit_type",
                value: preset.unitType || matchedProduct?.unit_type || "",
                options: [
                    { value: "", label: "Unit: Auto (from title)" },
                    { value: "kg", label: "kg (per kilogram)" },
                    { value: "L", label: "L (per liter)" },
                    { value: "un", label: "un (per unit)" },
                ],
                ariaLabel: "Select unit type",
                compact: true,
            },
            () => {}
        );
    }

    const nameInput = document.getElementById("manual-price-product-name");
    const titleInput = document.getElementById("manual-price-title");
    const valueInput = document.getElementById("manual-price-value");
    const wholesaleValInput = document.getElementById("manual-price-wholesale-value");
    const wholesaleQtyInput = document.getElementById("manual-price-wholesale-qty");
    const dateInput = document.getElementById("manual-price-date");

    if (nameInput) nameInput.value = preset.productName || "";
    if (titleInput) titleInput.value = preset.title || "";
    if (valueInput) valueInput.value = preset.price !== undefined && preset.price !== null ? String(preset.price) : "";
    if (wholesaleValInput) {
        wholesaleValInput.value =
            preset.wholesalePrice !== undefined && preset.wholesalePrice !== null
                ? String(preset.wholesalePrice)
                : "";
    }
    if (wholesaleQtyInput) {
        wholesaleQtyInput.value =
            preset.wholesaleMinQty !== undefined && preset.wholesaleMinQty !== null
                ? String(preset.wholesaleMinQty)
                : "";
    }
    if (dateInput) dateInput.value = compare.asOfDate || localTodayIso();

    manualPriceContext = {
        storeSlug: defaultStoreSlug,
        productId: requestedProductId,
        skuId: preset.skuId || null,
        latestScrapedDate: preset.latestScrapedDate || "",
    };

    syncManualPriceNewProductVisibility(requestedProductId);
    modal.classList?.remove("hidden");
}

export function bindDashboardEvents() {
    const tbody = document.getElementById("compare-tbody");
    const runScrapeBtn = document.getElementById("run-scrape-btn");
    const addAllBtn = document.getElementById("add-all-cart-btn");
    const cepForm = document.getElementById("cep-form");
    const cepInput = document.getElementById("cep-input");

    if (tbody) {
        attachSelectContainer(tbody, async ({ value, selectEl }) => {
            if (!selectEl?.dataset?.watchlistCategory) return;
            const productId = Number(selectEl.dataset.productId);
            if (!productId) return;
            const nextCategory = value || null;
            try {
                await updateWatchlistProduct(productId, { category: nextCategory });
                showToast(
                    nextCategory ? `Updated aisle category to "${nextCategory}".` : "Cleared aisle category.",
                    "ok"
                );
                await refreshCompare({ reSimulateCart: false });
            } catch (err) {
                showToast(`Category update failed: ${err.message}`, "error");
            }
        });

        tbody.addEventListener("click", async (event) => {
            const manualTrigger = event.target?.closest?.("button[data-manual-price-trigger]");
            if (manualTrigger) {
                openManualPriceModal({
                    storeSlug: manualTrigger.dataset?.storeSlug || "",
                    productId: manualTrigger.dataset?.productId || "",
                    skuId: manualTrigger.dataset?.skuId || "",
                    title: manualTrigger.dataset?.title || "",
                    price: manualTrigger.dataset?.price || "",
                    wholesalePrice: manualTrigger.dataset?.wholesalePrice || "",
                    wholesaleMinQty: manualTrigger.dataset?.wholesaleMinQty || "",
                    latestScrapedDate: manualTrigger.dataset?.latestScrapedDate || "",
                });
                return;
            }

            const btn = event.target?.closest?.("button[data-row-action]");
            if (!btn) return;

            const action = btn.dataset.rowAction;
            const productId = Number(btn.dataset.productId);
            const productName = btn.dataset.productName || `Product #${productId}`;
            if (!productId) return;

            if (action === "trend") {
                await loadProductHistory(productId, productName);
            } else if (action === "add-cart") {
                adjustCartQuantity(productId, 1);
                await runCartSimulation();
                showToast("Added item to Click & Collect cart.", "ok");
            } else if (action === "delete") {
                btn.disabled = true;
                try {
                    await deleteWatchlistProduct(productId);
                    showToast(`Removed "${productName}" from watchlist.`, "ok");
                    await Promise.all([refreshCompare(), refreshGroceryList()]);
                } catch (err) {
                    showToast(`Delete failed: ${err.message}`, "error");
                    btn.disabled = false;
                }
            }
        });
    }

    if (addAllBtn) {
        addAllBtn.addEventListener("click", async () => {
            if (!addAllWatchlistToCart()) {
                showToast("No watchlist products to add.", "warn");
                return;
            }
            await runCartSimulation();
            showToast("Added all watchlist products to cart.", "ok");
        });
    }

    if (runScrapeBtn) {
        runScrapeBtn.addEventListener("click", async () => {
            runScrapeBtn.disabled = true;
            setState((s) => {
                s.scraping = true;
            });
            showToast("Running Click & Collect watchlist scrape...", "ok");
            try {
                const summary = await triggerScrape(false);
                if (summary.skipped_locked) {
                    showToast("Scrape skipped: another scrape is already running.", "info");
                } else {
                    const scraped = Number(summary.scraped ?? 0);
                    const inStock = Number(summary.in_stock ?? 0);
                    const errors = Number(summary.errors ?? 0);
                    showToast(
                        `Scrape complete: ${scraped} scraped, ${inStock} in stock, ${errors} errors.`,
                        errors > 0 ? "warn" : "ok"
                    );
                }
                await refreshSessions();
                await refreshCompare();
            } catch (err) {
                showToast(`Scrape failed: ${err.message}`, "error");
            } finally {
                setState((s) => {
                    s.scraping = false;
                });
                runScrapeBtn.disabled = false;
            }
        });
    }

    if (cepForm && cepInput) {
        cepForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const cep = normalizeCep(cepInput.value);
            if (cep.length !== 8) {
                showToast("CEP must contain 8 digits (e.g. 31270110).", "warn");
                return;
            }
            cepInput.value = cep;
            setState((s) => {
                s.cep = cep;
            });

            try {
                const { stores, sessions } = getState();
                const sessionsBySlug = new Map(sessions.map((sess) => [sess.store_slug, sess]));
                const vtexStores = stores.filter((store) => store.source_type !== "manual");
                const updates = await Promise.all(
                    vtexStores.map((store) => {
                        const existing = sessionsBySlug.get(store.slug);
                        const payload = existing?.sales_channel
                            ? { cep, sales_channel: existing.sales_channel }
                            : { cep };
                        return updateSession(store.slug, payload);
                    })
                );
                const freshSessions = await getSessions();
                setState((s) => {
                    s.sessions = Array.isArray(freshSessions) ? freshSessions : updates;
                });
                renderSessionBadges();
                const activeQuery = getState().search.query;
                if (activeQuery) {
                    await runSearch(activeQuery);
                }
                showToast(`Updated pickup CEP to ${cep}.`, "ok");
            } catch (err) {
                showToast(`CEP update failed: ${err.message}`, "error");
            }
        });
    }

    const homeSettingsBtn = document.getElementById("home-settings-btn");
    const homeSettingsModal = document.getElementById("home-settings-modal");
    const homeSettingsCancelBtn = document.getElementById("home-settings-cancel-btn");
    const homeSettingsForm = document.getElementById("home-settings-form");

    if (homeSettingsBtn) {
        homeSettingsBtn.addEventListener("click", () => {
            openHomeSettingsModal();
        });
    }
    if (homeSettingsCancelBtn && homeSettingsModal) {
        homeSettingsCancelBtn.addEventListener("click", () => closeModal(homeSettingsModal));
    }
    if (homeSettingsModal) {
        homeSettingsModal.addEventListener("click", (event) => {
            if (event.target === homeSettingsModal) {
                closeModal(homeSettingsModal);
            }
        });
    }
    if (homeSettingsForm) {
        homeSettingsForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const addrInput = document.getElementById("home-address-input");
            const homeCepInput = document.getElementById("home-cep-input");
            const latInput = document.getElementById("home-lat-input");
            const lngInput = document.getElementById("home-lng-input");
            const transportInput = document.getElementById("home-transport-cost-input");

            const prevSettings = getState().settings || {};
            const homeAddress = (addrInput?.value || "").trim();
            const homeCep = normalizeCep(homeCepInput?.value || "");
            const rawLat = String(latInput?.value ?? "").trim();
            const rawLng = String(lngInput?.value ?? "").trim();
            const latBlank = rawLat === "";
            const lngBlank = rawLng === "";

            if (!homeAddress) {
                showToast("Home address is required.", "warn");
                return;
            }
            if (homeCep.length !== 8) {
                showToast("Home CEP must contain 8 digits.", "warn");
                return;
            }
            if (latBlank !== lngBlank) {
                showToast("Provide both latitude and longitude, or leave both blank to auto-geocode.", "warn");
                return;
            }

            const addressChanged = homeAddress !== String(prevSettings.home_address || "").trim();
            const settingsPayload = {
                home_address: homeAddress,
                cep: homeCep,
            };

            if (!latBlank && !lngBlank) {
                const homeLat = Number(rawLat);
                const homeLng = Number(rawLng);
                if (
                    !Number.isFinite(homeLat) ||
                    !Number.isFinite(homeLng) ||
                    homeLat < -90 ||
                    homeLat > 90 ||
                    homeLng < -180 ||
                    homeLng > 180 ||
                    (homeLat === 0 && homeLng === 0)
                ) {
                    showToast("Enter valid non-zero WGS84 latitude and longitude.", "warn");
                    return;
                }
                const prevLat = prevSettings.home_lat;
                const prevLng = prevSettings.home_lng;
                const coordsUnmodified =
                    prevLat !== undefined &&
                    prevLat !== null &&
                    prevLng !== undefined &&
                    prevLng !== null &&
                    Math.abs(homeLat - Number(prevLat)) < 1e-9 &&
                    Math.abs(homeLng - Number(prevLng)) < 1e-9;

                if (!(addressChanged && coordsUnmodified)) {
                    settingsPayload.home_lat = homeLat;
                    settingsPayload.home_lng = homeLng;
                }
            }
            if (transportInput) {
                const rawTransport = String(transportInput.value ?? "").trim();
                const transportCost = Number(rawTransport);
                if (rawTransport === "" || !Number.isFinite(transportCost) || transportCost < 0 || transportCost > 100) {
                    showToast("Fuel/transport cost per km must be between 0 and 100.", "warn");
                    return;
                }
                settingsPayload.transport_cost_per_km = Math.round(transportCost * 100) / 100;
            }

            try {
                const updated = await updateSettings(settingsPayload);
                const prevCep = getState().cep;
                setState((s) => {
                    s.settings = updated;
                    if (updated?.cep && updated.cep !== prevCep) {
                        s.cep = updated.cep;
                    }
                });
                if (cepInput && updated?.cep && updated.cep !== prevCep) {
                    cepInput.value = updated.cep;
                }
                updateHomeOriginLabel();
                closeModal(homeSettingsModal);
                await Promise.all([refreshSessions(), refreshCompare()]);
                showToast("Updated home origin settings and recalculated travel times.", "ok");
            } catch (err) {
                showToast(`Home settings update failed: ${err.message}`, "error");
            }
        });
    }

    const addManualStoreBtn = document.getElementById("add-manual-store-btn");
    const manualStoreModal = document.getElementById("manual-store-modal");
    const manualStoreCancelBtn = document.getElementById("manual-store-cancel-btn");
    const manualStoreForm = document.getElementById("manual-store-form");

    if (addManualStoreBtn) {
        addManualStoreBtn.addEventListener("click", () => {
            openManualStoreModal();
        });
    }
    if (manualStoreCancelBtn && manualStoreModal) {
        manualStoreCancelBtn.addEventListener("click", () => closeModal(manualStoreModal));
    }
    if (manualStoreModal) {
        manualStoreModal.addEventListener("click", (event) => {
            if (event.target === manualStoreModal) {
                closeModal(manualStoreModal);
            }
        });
    }
    if (manualStoreForm) {
        manualStoreForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const name = (document.getElementById("manual-store-name")?.value || "").trim();
            const branchName = (document.getElementById("manual-store-branch")?.value || "").trim();
            const branchAddress = (document.getElementById("manual-store-address")?.value || "").trim();
            const branchNeighborhood = (document.getElementById("manual-store-neighborhood")?.value || "").trim();
            const rawCep = document.getElementById("manual-store-cep")?.value || "";
            const cep = normalizeCep(rawCep || getState().settings?.cep || getState().cep || "31270110");
            const rawLat = String(document.getElementById("manual-store-lat")?.value || "").trim();
            const rawLng = String(document.getElementById("manual-store-lng")?.value || "").trim();

            if (!name) {
                showToast("Market name is required.", "warn");
                return;
            }
            if (cep.length !== 8) {
                showToast("CEP must contain 8 digits.", "warn");
                return;
            }
            const hasLat = rawLat !== "";
            const hasLng = rawLng !== "";
            if (hasLat !== hasLng) {
                showToast("Provide both latitude and longitude, or leave both blank.", "warn");
                return;
            }
            let latitude = null;
            let longitude = null;
            if (hasLat && hasLng) {
                latitude = Number(rawLat);
                longitude = Number(rawLng);
                if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
                    showToast("Enter valid numeric coordinates.", "warn");
                    return;
                }
            }

            try {
                const created = await createManualStore({
                    name,
                    branch_name: branchName || null,
                    branch_address: branchAddress || null,
                    branch_neighborhood: branchNeighborhood || null,
                    cep,
                    latitude,
                    longitude,
                });
                closeModal(manualStoreModal);
                const health = await getHealth().catch(() => null);
                if (health && Array.isArray(health.stores)) {
                    setState((s) => {
                        s.stores = health.stores;
                    });
                }
                await Promise.all([refreshSessions(), refreshCompare()]);
                renderStorePills();
                showToast(`Added local market "${created.store_name || name}".`, "ok");
            } catch (err) {
                showToast(`Failed to add local market: ${err.message}`, "error");
            }
        });
    }

    const openManualPriceBtn = document.getElementById("open-manual-price-btn");
    const manualPriceModal = document.getElementById("manual-price-modal");
    const manualPriceCancelBtn = document.getElementById("manual-price-cancel-btn");
    const manualPriceForm = document.getElementById("manual-price-form");

    if (openManualPriceBtn) {
        openManualPriceBtn.addEventListener("click", () => {
            openManualPriceModal();
        });
    }
    if (manualPriceCancelBtn && manualPriceModal) {
        manualPriceCancelBtn.addEventListener("click", () => closeModal(manualPriceModal));
    }
    if (manualPriceModal) {
        manualPriceModal.addEventListener("click", (event) => {
            if (event.target === manualPriceModal) {
                closeModal(manualPriceModal);
            }
        });
    }
    if (manualPriceForm) {
        manualPriceForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const storeSelect = document
                .getElementById("manual-price-store-container")
                ?.querySelector?.('[data-scout-select="true"]');
            const productSelect = document
                .getElementById("manual-price-product-container")
                ?.querySelector?.('[data-scout-select="true"]');
            const categorySelect = document
                .getElementById("manual-price-category-container")
                ?.querySelector?.('[data-scout-select="true"]');
            const unitTypeSelect = document
                .getElementById("manual-price-unit-type-container")
                ?.querySelector?.('[data-scout-select="true"]');

            const storeSlug = storeSelect ? getSelectValue(storeSelect) : "";
            const rawProductId = productSelect ? getSelectValue(productSelect) : "";
            const selectedProductId = rawProductId ? Number(rawProductId) : null;
            const productName = (document.getElementById("manual-price-product-name")?.value || "").trim();
            const category = !selectedProductId && categorySelect ? getSelectValue(categorySelect) || null : null;
            const unitType = unitTypeSelect ? getSelectValue(unitTypeSelect) || null : null;
            const title = (document.getElementById("manual-price-title")?.value || "").trim() || null;
            const rawPrice = String(document.getElementById("manual-price-value")?.value || "").trim();
            const rawWholesalePrice = String(
                document.getElementById("manual-price-wholesale-value")?.value || ""
            ).trim();
            const rawWholesaleQty = String(
                document.getElementById("manual-price-wholesale-qty")?.value || ""
            ).trim();
            const scrapedDate = (document.getElementById("manual-price-date")?.value || "").trim() || null;

            if (!storeSlug) {
                showToast("Select a manual local market first.", "warn");
                return;
            }
            if (!selectedProductId && !productName) {
                showToast("Select an existing product or enter a new product name.", "warn");
                return;
            }
            const price = Number(rawPrice);
            if (!rawPrice || !Number.isFinite(price) || price <= 0) {
                showToast("Enter a valid positive price.", "warn");
                return;
            }
            const hasWholesalePrice = rawWholesalePrice !== "";
            const hasWholesaleQty = rawWholesaleQty !== "";
            if (hasWholesalePrice !== hasWholesaleQty) {
                showToast("Provide both wholesale price and min quantity, or leave both blank.", "warn");
                return;
            }
            let wholesalePrice = null;
            let wholesaleMinQty = null;
            if (hasWholesalePrice && hasWholesaleQty) {
                wholesalePrice = Number(rawWholesalePrice);
                wholesaleMinQty = Number(rawWholesaleQty);
                if (!Number.isFinite(wholesalePrice) || wholesalePrice <= 0 || !Number.isInteger(wholesaleMinQty) || wholesaleMinQty < 2) {
                    showToast("Enter valid wholesale price and min quantity (>= 2).", "warn");
                    return;
                }
            }

            const { compare } = getState();
            const existingOffer = findExistingOffer(selectedProductId, storeSlug);
            const matchesContext = Boolean(
                manualPriceContext &&
                    manualPriceContext.storeSlug === storeSlug &&
                    String(manualPriceContext.productId || "") === String(selectedProductId || "")
            );
            if (!matchesContext) {
                manualPriceContext = null;
            }
            const contextSkuId = matchesContext ? manualPriceContext.skuId : null;
            const contextDate = matchesContext ? manualPriceContext.latestScrapedDate : "";
            const existingDate = contextDate || existingOffer?.latest_scraped_date || "";
            const effectiveDate = scrapedDate || compare.asOfDate || "";
            const replaceToday = Boolean(
                (contextSkuId || existingOffer) &&
                    existingDate &&
                    ((compare.asOfDate &&
                        existingDate === compare.asOfDate &&
                        (!scrapedDate || scrapedDate === compare.asOfDate)) ||
                        (effectiveDate && existingDate === effectiveDate))
            );

            try {
                await logManualPrice({
                    store_slug: storeSlug,
                    product_id: selectedProductId,
                    product_name: selectedProductId ? null : productName,
                    category,
                    sku_id: contextSkuId || existingOffer?.sku_id || null,
                    title,
                    price,
                    unit_type: unitType,
                    wholesale_price: wholesalePrice,
                    wholesale_min_qty: wholesaleMinQty,
                    in_stock: true,
                    scraped_date: scrapedDate,
                    replace_today: replaceToday,
                });
                manualPriceContext = null;
                closeModal(manualPriceModal);
                await Promise.all([refreshCompare(), refreshGroceryList()]);
                showToast("Saved manual market price snapshot.", "ok");
            } catch (err) {
                showToast(`Failed to save manual price: ${err.message}`, "error");
            }
        });
    }

    const openStoreRulesBtn = document.getElementById("open-store-rules-btn");
    const storeRulesModal = document.getElementById("store-rules-modal");
    const storeRulesCancelBtn = document.getElementById("store-rules-cancel-btn");
    const storeRulesForm = document.getElementById("store-rules-form");
    const cartResultsEl = document.getElementById("cart-results");

    if (openStoreRulesBtn && !boundDashboardEls.has(openStoreRulesBtn)) {
        boundDashboardEls.add(openStoreRulesBtn);
        openStoreRulesBtn.addEventListener("click", () => {
            openStoreRulesModal();
        });
    }
    if (cartResultsEl && !boundDashboardEls.has(cartResultsEl)) {
        boundDashboardEls.add(cartResultsEl);
        cartResultsEl.addEventListener("click", (event) => {
            const trigger = event.target?.closest?.("button[data-store-rules-trigger]");
            if (!trigger) return;
            const slug = trigger.dataset?.storeSlug || trigger.getAttribute?.("data-store-slug") || "";
            openStoreRulesModal(slug);
        });
    }
    if (storeRulesCancelBtn && storeRulesModal && !boundDashboardEls.has(storeRulesCancelBtn)) {
        boundDashboardEls.add(storeRulesCancelBtn);
        storeRulesCancelBtn.addEventListener("click", () => closeModal(storeRulesModal));
    }
    if (storeRulesModal && !boundDashboardEls.has(storeRulesModal)) {
        boundDashboardEls.add(storeRulesModal);
        storeRulesModal.addEventListener("click", (event) => {
            if (event.target === storeRulesModal) {
                closeModal(storeRulesModal);
            }
        });
    }
    if (storeRulesForm && !boundDashboardEls.has(storeRulesForm)) {
        boundDashboardEls.add(storeRulesForm);
        storeRulesForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const storeSelect = document
                .getElementById("store-rules-store-container")
                ?.querySelector?.('[data-scout-select="true"]');
            const storeSlug = storeSelect ? getSelectValue(storeSelect) : "";
            if (!storeSlug) {
                showToast("Select a store first.", "warn");
                return;
            }

            const rawMinPickup = String(document.getElementById("store-rules-min-pickup")?.value ?? "").trim();
            const rawMinDelivery = String(document.getElementById("store-rules-min-delivery")?.value ?? "").trim();
            const rawBaseDelivery = String(document.getElementById("store-rules-base-delivery")?.value ?? "").trim();
            const rawFreeAbove = String(document.getElementById("store-rules-free-above")?.value ?? "").trim();

            const minOrderPickup = rawMinPickup === "" ? 0 : Number(rawMinPickup);
            const minOrderDelivery = rawMinDelivery === "" ? 0 : Number(rawMinDelivery);
            if (
                !Number.isFinite(minOrderPickup) ||
                minOrderPickup < 0 ||
                minOrderPickup > 100000 ||
                !Number.isFinite(minOrderDelivery) ||
                minOrderDelivery < 0 ||
                minOrderDelivery > 100000
            ) {
                showToast("Minimum orders must be between 0 and 100,000.", "warn");
                return;
            }

            let baseDeliveryFee = null;
            if (rawBaseDelivery !== "") {
                baseDeliveryFee = Number(rawBaseDelivery);
                if (!Number.isFinite(baseDeliveryFee) || baseDeliveryFee < 0 || baseDeliveryFee > 10000) {
                    showToast("Base delivery fee must be between 0 and 10,000.", "warn");
                    return;
                }
            }

            let freeDeliveryAbove = null;
            if (rawFreeAbove !== "") {
                freeDeliveryAbove = Number(rawFreeAbove);
                if (!Number.isFinite(freeDeliveryAbove) || freeDeliveryAbove < 0 || freeDeliveryAbove > 100000) {
                    showToast("Free delivery threshold must be between 0 and 100,000.", "warn");
                    return;
                }
            }

            try {
                const updatedStore = await updateStoreRules(storeSlug, {
                    min_order_pickup: Math.round(minOrderPickup * 100) / 100,
                    min_order_delivery: Math.round(minOrderDelivery * 100) / 100,
                    base_delivery_fee:
                        baseDeliveryFee !== null ? Math.round(baseDeliveryFee * 100) / 100 : null,
                    free_delivery_above:
                        freeDeliveryAbove !== null ? Math.round(freeDeliveryAbove * 100) / 100 : null,
                });
                syncStoreRulesInState(updatedStore);
                closeModal(storeRulesModal);
                await Promise.all([refreshSessions(), refreshCompare()]);
                showToast(`Updated fee & min-order rules for ${updatedStore.name || storeSlug}.`, "ok");
            } catch (err) {
                showToast(`Store rules update failed: ${err.message}`, "error");
            }
        });
    }

    if (typeof document !== "undefined" && typeof document.addEventListener === "function" && !boundDocuments.has(document)) {
        boundDocuments.add(document);
        document.addEventListener("keydown", (event) => {
            if (event?.key === "Escape") {
                closeAllModals();
            }
        });
    }
}

export async function bootstrap() {
    initSelectDelegation();
    initSearch({
        onPinned: async (saved, linkingItemId) => {
            if (linkingItemId) {
                try {
                    await updateGroceryListItem(linkingItemId, { product_id: saved.id });
                    setState((s) => {
                        s.groceryList.linkingItemId = null;
                    });
                    renderLinkingHint();
                    await refreshGroceryList();
                    showToast(`Linked "${saved.name}" to your grocery list item.`, "ok");
                } catch (err) {
                    showToast(`Failed to link grocery item: ${err.message}`, "error");
                }
            }
            await refreshCompare();
        },
        onSearched: async () => {
            await refreshSessions();
        },
        showToast,
    });
    initGroceryList({
        onSearchDeals: async (item) => {
            renderLinkingHint();
            await runSearch(item.name);
        },
        onSimulateFullList: async () => {
            await runCartSimulation();
        },
        showToast,
    });
    initCharts();
    initCart({ showToast });
    initChecklist();
    bindDashboardEvents();

    try {
        const [health, sessions, settings, storesResp] = await Promise.all([
            getHealth(),
            getSessions(),
            getSettings().catch(() => null),
            getStores().catch(() => null),
        ]);
        setState((s) => {
            s.stores = Array.isArray(storesResp) && storesResp.length > 0 ? storesResp : health.stores || [];
            s.sessions = Array.isArray(sessions) ? sessions : [];
            if (settings && typeof settings === "object") {
                s.settings = settings;
            }
            if (s.sessions.length > 0 && s.sessions[0].cep) {
                s.cep = s.sessions[0].cep;
            } else if (settings?.cep) {
                s.cep = settings.cep;
            }
        });
        const cepInput = document.getElementById("cep-input");
        if (cepInput) cepInput.value = getState().cep;
        updateHomeOriginLabel();
        renderSessionBadges();
        renderSearchSubtitle();
    } catch (err) {
        showToast(`Initial status load failed: ${err.message}`, "error");
    }

    await Promise.all([refreshCompare({ reSimulateCart: false }), refreshGroceryList()]);
    renderChecklist();
    refreshIcons();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("DOMContentLoaded", bootstrap);
}
