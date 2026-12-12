/**
 * Dashboard entrypoint: hydrates state, renders watchlist comparison table,
 * and coordinates search, charts, split-cart, CEP sessions, and scrape runs.
 */

import {
    deleteWatchlistProduct,
    getHealth,
    getSessions,
    getWatchlistCompare,
    triggerScrape,
    updateSession,
} from "./api.js";
import { addAllWatchlistToCart, adjustCartQuantity, initCart, renderCart, runCartSimulation } from "./cart.js";
import { initCharts, loadProductHistory } from "./charts.js";
import { initSearch, renderSearchResults, renderStorePills, runSearch } from "./search.js";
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

let toastTimer = null;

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
    const activeStores = stores.length > 0 ? stores : compare.stores || [];
    if (activeStores.length === 0) return;
    const names = activeStores.map((store) => store.name).join(", ");
    subtitle.textContent = `Query ${names} pickup-in-point inventory and pin SKUs to your watchlist.`;
}

export function renderSessionBadges() {
    const container = document.getElementById("session-badges");
    if (!container) return;
    const { stores, sessions, cep } = getState();
    const sessionBySlug = new Map(sessions.map((s) => [s.store_slug, s]));

    container.innerHTML = stores
        .map((store) => {
            const sess = sessionBySlug.get(store.slug);
            const branchName = sess?.pickup_branch_name || "";
            const neighborhood = sess?.branch_neighborhood || "";
            const fallbackCep = sess?.cep || cep || "31270110";
            const label = branchName
                ? neighborhood
                    ? `${branchName} · ${neighborhood}`
                    : branchName
                : neighborhood || `CEP ${fallbackCep}`;
            const titleText = [`${store.name}: ${label}`, sess?.branch_address].filter(Boolean).join(" — ");
            const mapsHref = safeHttpUrl(sess?.maps_url);
            const mapsHtml = mapsHref
                ? `<a href="${escapeHtml(mapsHref)}" target="_blank" rel="noopener noreferrer" class="inline-flex shrink-0 items-center gap-0.5 text-sky-400 hover:text-sky-300 hover:underline" title="${escapeHtml(sess?.branch_address || "Open branch in Google Maps")}" aria-label="Open ${escapeHtml(store.name)} pickup branch in Google Maps"><i data-lucide="map-pin" class="h-3 w-3"></i><span>Maps</span></a>`
                : "";
            return `<span class="inline-flex max-w-[300px] min-w-0 items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900/70 px-2.5 py-1 text-slate-300" title="${escapeHtml(titleText)}"><strong class="shrink-0 text-slate-100">${escapeHtml(store.name)}:</strong> <span class="min-w-0 truncate">${escapeHtml(label)}</span>${mapsHtml}</span>`;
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

function renderCompareTable() {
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
                .map((store) => `<th class="min-w-[165px] py-2.5 px-3 font-semibold">${escapeHtml(store.name)}</th>`)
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
                .map((store) => renderOfferCell(offersBySlug.get(store.slug)))
                .join("");

            return `
                <tr data-product-id="${product.product_id}" class="hover:bg-slate-900/40">
                    <td class="py-3 pr-4 align-top">
                        <div class="flex flex-wrap items-center gap-1.5">
                            <span class="font-medium text-slate-100">${escapeHtml(product.name)}</span>
                            ${product.product_is_30d_low ? '<span class="scout-badge scout-badge-low">30d Low</span>' : ""}
                        </div>
                        <div class="mt-0.5 text-[11px] text-slate-400">
                            Query: ${escapeHtml(product.target_query)}
                            ${product.best_unit_price !== null ? ` · Best: <span class="tabular-nums text-emerald-300">${formatUnitPrice(product.best_unit_price, product.best_unit_type)}</span>` : ""}
                        </div>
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

function renderOfferCell(offer) {
    if (!offer) {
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
    const deltaText =
        !offer.is_30d_low && offer.delta_from_30d_low_pct !== null && offer.delta_from_30d_low_pct > 0
            ? `<span class="tabular-nums text-[11px] text-slate-400">+${Number(offer.delta_from_30d_low_pct).toFixed(1)}% vs 30d low</span>`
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
                </div>
                ${wholesaleHtml}
                ${deltaText}
                <div>${linkHtml}</div>
            </div>
        </td>
    `;
}

function bindDashboardEvents() {
    const tbody = document.getElementById("compare-tbody");
    const runScrapeBtn = document.getElementById("run-scrape-btn");
    const addAllBtn = document.getElementById("add-all-cart-btn");
    const cepForm = document.getElementById("cep-form");
    const cepInput = document.getElementById("cep-input");

    if (tbody) {
        tbody.addEventListener("click", async (event) => {
            const btn = event.target.closest("button[data-row-action]");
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
                    await refreshCompare();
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
                const updates = await Promise.all(
                    stores.map((store) => {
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
}

async function bootstrap() {
    initSearch({
        onPinned: async () => {
            await refreshCompare();
        },
        onSearched: async () => {
            await refreshSessions();
        },
        showToast,
    });
    initCharts();
    initCart();
    bindDashboardEvents();

    try {
        const [health, sessions] = await Promise.all([getHealth(), getSessions()]);
        setState((s) => {
            s.stores = health.stores || [];
            s.sessions = Array.isArray(sessions) ? sessions : [];
            if (s.sessions.length > 0 && s.sessions[0].cep) {
                s.cep = s.sessions[0].cep;
            }
        });
        const cepInput = document.getElementById("cep-input");
        if (cepInput) cepInput.value = getState().cep;
        renderSessionBadges();
        renderSearchSubtitle();
    } catch (err) {
        showToast(`Initial status load failed: ${err.message}`, "error");
    }

    await refreshCompare({ reSimulateCart: false });
    refreshIcons();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("DOMContentLoaded", bootstrap);
}
