/**
 * 30-day price history Chart.js 4.4.7 panel with in-place updates (ADR-004).
 */

import { getProductHistory } from "./api.js";
import { escapeHtml, formatBrl, getState, setState } from "./state.js";

const SERIES_PALETTE = [
    "#10b981",
    "#38bdf8",
    "#f59e0b",
    "#a78bfa",
    "#fb7185",
];

let chartInstance = null;

export function initCharts() {
    const closeBtn = document.getElementById("history-close-btn");
    const rangePills = document.getElementById("history-range-pills");

    if (closeBtn) {
        closeBtn.addEventListener("click", () => {
            setState((s) => {
                s.history.open = false;
            });
            const panel = document.getElementById("history-panel");
            if (panel) panel.classList.add("hidden");
        });
    }

    if (rangePills) {
        rangePills.addEventListener("click", async (event) => {
            const btn = event.target.closest("button[data-days]");
            if (!btn) return;
            const days = Number(btn.dataset.days) || 30;
            const { productId, productName } = getState().history;
            if (!productId) return;
            await loadProductHistory(productId, productName, days);
        });
    }
}

export async function loadProductHistory(productId, productName = "", days = null) {
    const activeDays = days || getState().history.days || 30;
    setState((s) => {
        s.history.open = true;
        s.history.loading = true;
        s.history.error = null;
        s.history.productId = productId;
        s.history.productName = productName || s.history.productName;
        s.history.days = activeDays;
    });

    const panel = document.getElementById("history-panel");
    if (panel) panel.classList.remove("hidden");
    updateRangePills(activeDays);

    const heading = document.getElementById("history-heading");
    const subtitle = document.getElementById("history-subtitle");
    if (heading) heading.textContent = `Price Trend — ${productName || `Product #${productId}`}`;
    if (subtitle) subtitle.textContent = `Loading ${activeDays}-day Click & Collect history...`;

    try {
        const data = await getProductHistory(productId, activeDays);
        setState((s) => {
            s.history.loading = false;
            s.history.data = data;
            s.history.productName = data.name || productName;
        });
        renderHistoryChart(data);
    } catch (err) {
        setState((s) => {
            s.history.loading = false;
            s.history.error = err.message;
        });
        if (subtitle) subtitle.textContent = `Failed to load history: ${err.message}`;
    }
}

function updateRangePills(activeDays) {
    const rangePills = document.getElementById("history-range-pills");
    if (!rangePills) return;
    rangePills.querySelectorAll("button[data-days]").forEach((btn) => {
        const isActive = Number(btn.dataset.days) === Number(activeDays);
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    });
}

function renderHistoryChart(data) {
    const heading = document.getElementById("history-heading");
    const subtitle = document.getElementById("history-subtitle");
    const fallbackEl = document.getElementById("history-fallback");
    const canvas = document.getElementById("price-history-canvas");

    if (heading) {
        heading.textContent = `Price Trend — ${data.name}`;
    }

    const dates = Array.isArray(data.dates) ? data.dates : [];
    const seriesList = Array.isArray(data.series) ? data.series : [];

    if (subtitle) {
        const minSummary = seriesList
            .filter((s) => s.min_price !== null && s.min_price !== undefined)
            .map((s) => `${s.store_name}: min ${formatBrl(s.min_price)}`)
            .join(" · ");
        subtitle.textContent = `${data.days}-day window (${dates.length} day(s))${minSummary ? ` · ${minSummary}` : ""}`;
    }

    if (typeof window === "undefined" || typeof window.Chart !== "function") {
        if (fallbackEl) {
            fallbackEl.classList.remove("hidden");
            fallbackEl.innerHTML = `Chart.js is unavailable offline. Latest series count: ${escapeHtml(String(seriesList.length))}.`;
        }
        return;
    }

    if (fallbackEl) {
        fallbackEl.classList.add("hidden");
    }
    if (!canvas) return;

    const datasets = seriesList.map((series, idx) => {
        const color = SERIES_PALETTE[idx % SERIES_PALETTE.length];
        const pointByDate = new Map((series.points || []).map((pt) => [pt.scraped_date, pt]));
        const values = dates.map((d) => {
            const pt = pointByDate.get(d);
            if (!pt || !pt.in_stock || pt.price === null || pt.price === undefined) {
                return null;
            }
            return Number(pt.price);
        });

        return {
            label: `${series.store_name} (${series.sku_id})`,
            data: values,
            borderColor: color,
            backgroundColor: `${color}26`,
            borderWidth: 2,
            pointRadius: 3,
            pointHoverRadius: 5,
            tension: 0.2,
            spanGaps: false,
        };
    });

    if (!chartInstance) {
        const ctx = canvas.getContext("2d");
        chartInstance = new window.Chart(ctx, {
            type: "line",
            data: {
                labels: dates,
                datasets,
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                interaction: {
                    mode: "index",
                    intersect: false,
                },
                plugins: {
                    legend: {
                        labels: {
                            color: "#cbd5e1",
                            boxWidth: 12,
                        },
                    },
                    tooltip: {
                        callbacks: {
                            label(ctx) {
                                const val = ctx.parsed.y;
                                if (val === null || val === undefined) {
                                    return `${ctx.dataset.label}: Out of stock`;
                                }
                                return `${ctx.dataset.label}: ${formatBrl(val)}`;
                            },
                        },
                    },
                },
                scales: {
                    x: {
                        ticks: { color: "#94a3b8" },
                        grid: { color: "rgba(30, 41, 59, 0.7)" },
                    },
                    y: {
                        ticks: {
                            color: "#94a3b8",
                            callback(value) {
                                return formatBrl(value);
                            },
                        },
                        grid: { color: "rgba(30, 41, 59, 0.7)" },
                    },
                },
            },
        });
        return;
    }

    // ADR-004: update existing Chart.js instance in place without destroying/recreating canvas
    chartInstance.data.labels = dates;
    chartInstance.data.datasets = datasets;
    chartInstance.update('none');
}
