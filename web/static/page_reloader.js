// Loaded once from <head> (defer) and kept across Turbo visits: per-page setup runs through onPageLoad,
// global listeners are added only once.

// Runs fn for the current page and again after every Turbo visit. On a full page load Turbo fires
// turbo:load when the document becomes interactive, which is before deferred scripts run, so the
// current page is set up right away. A marker on <body> (replaced on every visit) prevents a double run.
function onPageLoad(name, fn) {
    const run = () => {
        const key = 'init' + name;
        if (!document.body || document.body.dataset[key]) return;
        document.body.dataset[key] = '1';
        fn();
    };
    document.addEventListener('turbo:load', run);
    // Turbo caches a copy of <body>; drop the marker so a restored page is set up again.
    document.addEventListener('turbo:before-cache', () => {
        if (document.body) delete document.body.dataset['init' + name];
    });
    run();
}

// Shows the progress of the scan started by "Add site" (?scanning=<site id>) by asking the server
// for its status about once a second, and reloads the page when the scan has finished.
function initScanOverlay() {
    const params = new URLSearchParams(window.location.search);
    const siteId = params.get('scanning');
    if (!siteId) return;

    const overlay = document.getElementById('scan-overlay');
    if (!overlay) return;
    const card = overlay.querySelector('.scan-card');
    const urlEl = document.getElementById('scan-target-url');
    const linksEl = document.getElementById('scan-links-count');
    const messageEl = document.getElementById('scan-message');

    if (urlEl) urlEl.textContent = params.get('url') || 'your site';
    overlay.classList.add('is-visible');
    document.body.style.overflow = 'hidden';

    const POLL_MS = 1000;
    const GIVE_UP_MS = 120000;   // the scan keeps running on the server; the page just stops waiting
    const startedAt = Date.now();
    let timer = null;
    let stopped = false;

    const reload = () => {
        stopped = true;
        const path = window.location.pathname;
        if (window.Turbo) window.Turbo.visit(path, {action: 'replace'});
        else window.location.replace(path);
    };

    const render = (status) => {
        const steps = status.steps || {};
        overlay.querySelectorAll('[data-step]').forEach((li) => {
            li.classList.toggle('is-done', steps[li.dataset.step] === true);
        });
        if (linksEl) {
            const links = status.links;
            linksEl.textContent = links && links.total ? `${links.checked}/${links.total}` : '';
        }
    };

    const poll = async () => {
        if (stopped) return;
        if (Date.now() - startedAt > GIVE_UP_MS) return reload();
        let status = null;
        try {
            const response = await fetch(`/site/${encodeURIComponent(siteId)}/scan-status`,
                {headers: {Accept: 'application/json'}, cache: 'no-store'});
            if (response.ok) status = await response.json();
        } catch (e) {
            // network hiccup: try again on the next tick
        }
        if (stopped) return;

        if (status) {
            if (status.state === 'unknown') return reload();   // e.g. the server was restarted
            render(status);
            if (status.state === 'done') {
                card.classList.add('is-finished');
                timer = setTimeout(reload, 400);   // let the last checkmark show
                return;
            }
            if (status.state === 'failed') {
                card.classList.add('is-finished', 'is-failed');
                messageEl.textContent = status.message || 'The scan could not be completed.';
                messageEl.hidden = false;
                timer = setTimeout(reload, 3000);
                return;
            }
        }
        timer = setTimeout(poll, POLL_MS);
    };

    poll();
    document.addEventListener('turbo:before-cache', () => {
        stopped = true;
        clearTimeout(timer);
    }, {once: true});
}

onPageLoad('ScanOverlay', initScanOverlay);

(function siteDetailCharts() {
    window.SitePulse = window.SitePulse || {};

    function cssVar(name, fallback) {
        const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        return value || fallback;
    }

    let uptimeChart = null;
    let durationChart = null;
    let modalChart = null;

    // Up to 200 scans are drawn: point markers only make sense on short series.
    const MAX_POINTS_WITH_MARKERS = 50;

    function pointRadius(data, radius) {
        return data.labels.length > MAX_POINTS_WITH_MARKERS ? 0 : radius;
    }

    const SCAN_TIME_RE = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/;

    // Scan times come as "YYYY-MM-DD HH:MM:SS". Written out in full they are tilted and take up half of a
    // phone-wide chart, so the axis shows only the time when all scans are from one day, and the date over
    // the time otherwise. The tooltip still shows the full time.
    function shortTimeLabel(labels) {
        const days = new Set(labels.map((label) => String(label).slice(0, 10)));
        return function (value) {
            const label = this.getLabelForValue(value);
            const match = SCAN_TIME_RE.exec(label);
            if (!match) return label;
            const time = `${match[4]}:${match[5]}`;
            return days.size > 1 ? [`${match[2]}-${match[3]}`, time] : time;
        };
    }

    function baseScales(gridColor, labels) {
        return {
            x: {
                grid: {color: gridColor},
                ticks: {maxTicksLimit: 6, maxRotation: 0, autoSkipPadding: 12, callback: shortTimeLabel(labels)},
            },
        };
    }

    document.addEventListener('turbo:before-cache', () => {
        if (uptimeChart) {
            uptimeChart.destroy();
            uptimeChart = null;
        }
        if (durationChart) {
            durationChart.destroy();
            durationChart = null;
        }
        if (modalChart) {
            modalChart.destroy();
            modalChart = null;
        }
    });


    function uptimeConfig(data, colors) {
        return {
            type: 'line',
            data: {
                labels: data.labels,
                datasets: [{
                    data: data.uptime,
                    stepped: true,
                    borderColor: colors.green,
                    backgroundColor: colors.greenDim,
                    fill: true,
                    borderWidth: 2,
                    pointRadius: pointRadius(data, 3),
                    pointHoverRadius: 4,
                    pointHitRadius: 6,
                    pointBackgroundColor: (ctx) =>
                        ctx.raw === 1 ? colors.green : colors.red,
                }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                normalized: true,
                plugins: {legend: {display: false}},
                scales: {
                    ...baseScales(colors.grid, data.labels),
                    y: {
                        min: -0.15,
                        max: 1.15,
                        grid: {color: colors.grid},

                        afterBuildTicks: (axis) => {
                            axis.ticks = [{value: 0}, {value: 1}];
                        },
                        ticks: {
                            callback: (value) => (value === 1 ? 'Up' : value === 0 ? 'Down' : ''),
                        },
                    },
                },
            },
        };
    }

    function durationConfig(data, colors) {
        return {
            type: 'line',
            data: {
                labels: data.labels,
                datasets: [{
                    data: data.duration,
                    borderColor: colors.azure,
                    backgroundColor: colors.azureDim,
                    fill: true,
                    tension: 0.25,
                    borderWidth: 2,
                    pointRadius: pointRadius(data, 2),
                    pointHoverRadius: 4,
                    pointHitRadius: 6,
                    pointBackgroundColor: colors.azure,
                    spanGaps: true,
                }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                normalized: true,
                plugins: {legend: {display: false}},
                scales: {
                    ...baseScales(colors.grid, data.labels),
                    y: {
                        grid: {color: colors.grid},
                        ticks: {callback: (v) => `${v}ms`},
                    },
                },
            },
        };
    }

    function destroyChart(ref) {
        if (ref) ref.destroy();
        return null;
    }

    window.SitePulse.initDetailCharts = function initDetailCharts(data) {
        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                const uptimeCanvas = document.getElementById('uptime-chart');
                const durationCanvas = document.getElementById('duration-chart');
                if (!uptimeCanvas || !durationCanvas || typeof Chart === 'undefined') return;

                const colors = {
                    grid: cssVar('--border', '#262629'),
                    text: cssVar('--text-dim', '#a6a6ad'),
                    green: cssVar('--green', '#6fe3a8'),
                    greenDim: cssVar('--green-dim', 'rgba(111, 227, 168, 0.14)'),
                    azure: cssVar('--azure', '#4fa3ff'),
                    azureDim: cssVar('--azure-dim', 'rgba(79, 163, 255, 0.14)'),
                    red: cssVar('--red-bright', '#ff9086'),
                };

                Chart.defaults.color = colors.text;
                Chart.defaults.font.family = "'JetBrains Mono', ui-monospace, monospace";
                Chart.defaults.font.size = 11;

                uptimeChart = destroyChart(uptimeChart);
                durationChart = destroyChart(durationChart);


                uptimeChart = new Chart(uptimeCanvas, uptimeConfig(data, colors));
                durationChart = new Chart(durationCanvas, durationConfig(data, colors));

                const modal = document.getElementById('chart-modal');
                const modalTitle = document.getElementById('chart-modal-title');
                const modalCanvas = document.getElementById('chart-modal-canvas');
                const modalClose = document.getElementById('chart-modal-close');
                if (!modal || !modalCanvas) return;

                function openChartModal(kind) {
                    modalChart = destroyChart(modalChart);
                    const config = kind === 'uptime' ? uptimeConfig(data, colors) : durationConfig(data, colors);
                    modalTitle.textContent = kind === 'uptime' ? 'Uptime' : 'Response time';
                    modal.classList.add('is-visible');
                    modal.setAttribute('aria-hidden', 'false');
                    document.body.style.overflow = 'hidden';
                    modalChart = new Chart(modalCanvas, config);
                }

                function closeChartModal() {
                    modal.classList.remove('is-visible');
                    modal.setAttribute('aria-hidden', 'true');
                    document.body.style.overflow = '';
                    modalChart = destroyChart(modalChart);
                }

                document.querySelectorAll('[data-chart-expand]').forEach((btn) => {
                    btn.onclick = () => openChartModal(btn.getAttribute('data-chart-expand'));
                });

                if (modalClose) modalClose.onclick = closeChartModal;
                modal.onclick = (e) => {
                    if (e.target === modal) closeChartModal();
                };

                if (!window.__modalKeydownAttached) {
                    document.addEventListener('keydown', (e) => {
                        const activeModal = document.getElementById('chart-modal');
                        if (e.key === 'Escape' && activeModal && activeModal.classList.contains('is-visible')) {
                            closeChartModal();
                        }
                    });
                    window.__modalKeydownAttached = true;
                }
            });
        });
    };
})();

function showToastError(message) {
    let toast = document.querySelector('.toast-error');
    if (!toast) {
        toast = document.createElement('div');
        toast.className = 'toast-error';
        document.body.appendChild(toast);
    }
    toast.textContent = message;
    toast.classList.remove('is-visible');
    void toast.offsetWidth;
    toast.classList.add('is-visible');

    clearTimeout(toast._hideTimer);
    toast._hideTimer = setTimeout(() => {
        toast.classList.remove('is-visible');
    }, 4000);
}
(function searchSites(){
    if (window.__searchSites) return;
    window.__searchSites = true;
    document.addEventListener("input", (e) =>{
        if (e.target.id !== "site-search") return;
        const query = e.target.value.toLowerCase().trim();
        let visibleCount = 0;
        document.querySelectorAll(".site-card").forEach((card) => {
            const cardText = card.dataset.search.toLowerCase();
            const matches = cardText.includes(query);
            card.classList.toggle('is-hidden', !matches);
            if (matches){
                visibleCount++;
            }
        })
        document.getElementById("search-empty").classList.toggle("is-hidden",visibleCount > 0);
    })
})();

(function filterByStatus(){
    if (window.__filterByStatus) return;
    window.__filterByStatus = true;
    document.addEventListener("change", (e) => {
        if (e.target.id !== "status-filter") return;
        const status = e.target.value; // "all" | "active" | "paused"
        document.querySelectorAll(".site-card").forEach((card) => {
            const isActive = card.dataset.active === "true";
            const matches =
                status === "all" ||
                (status === "active" && isActive) ||
                (status === "paused" && !isActive);
            card.classList.toggle("is-hidden-status", !matches);
        });
    });
})();

(function setupToggleForms() {
    if (window.__toggleSetupDone) return;
    window.__toggleSetupDone = true;
    document.addEventListener('submit', async (e) => {
        const form = e.target;
        if (!form.classList.contains('toggle-form')) return;
        e.preventDefault();


        const btn = form.querySelector('.toggle-switch');
        if (!btn) return;

        btn.classList.toggle('is-on');
        const isOn = btn.classList.contains('is-on');

        btn.setAttribute('aria-checked', isOn);
        const newLabel = isOn ? 'Pause monitoring' : 'Resume monitoring';
        btn.setAttribute('aria-label', newLabel);
        btn.setAttribute('title', newLabel);

        const currentCard = form.closest('.site-card');
        const statusBadge = currentCard.querySelector('.status-badge');
        if (statusBadge) {
            if (isOn) {
                statusBadge.textContent = "Active";
                statusBadge.className = "status-badge status-badge--ok";
            } else {
                statusBadge.textContent = "Paused";
                statusBadge.className = "status-badge status-badge--paused";
            }
        }


        try {
            const response = await fetch(form.action, {
                method: form.method || 'POST',
                body: new FormData(form),
                headers: {
                    'X-Requested-With': 'XMLHttpRequest'
                }
            });

            if (response.status === 401) {
                // Signed out (e.g. the session expired): go to the login form, then back here.
                window.location.href = `/login?next=${encodeURIComponent(window.location.pathname)}`;
                return;
            }
            if (!response.ok) {
                throw new Error('Server Error');
            }

            const html = await response.text();
            const doc = new DOMParser().parseFromString(html, 'text/html');
            const FreshError = doc.querySelector('.error-banner');
            if (FreshError) {
                throw new Error(FreshError.textContent.trim());
            }

            const freshSidebar = doc.querySelector('.sidebar');
            const currentSidebar = document.querySelector('.sidebar');


            const siteId = form.closest('.site-card')?.dataset.siteId;
            const freshCard = doc.querySelector(`.site-card[data-site-id="${siteId}"]`);

            const applyUpdate = () => {
                if (freshSidebar && currentSidebar) {
                    currentSidebar.innerHTML = freshSidebar.innerHTML;
                }
                if (freshCard && currentCard) {
                    currentCard.innerHTML = freshCard.innerHTML;
                }
            };


            if (document.startViewTransition) {
                document.startViewTransition(applyUpdate);
            } else {
                applyUpdate();
            }


        } catch (error) {
            console.error('Error for changing status:', error);

            btn.classList.toggle('is-on');
            btn.setAttribute('aria-checked', !isOn);
            btn.setAttribute('aria-label', !isOn ? 'Pause monitoring' : 'Resume monitoring');
            btn.setAttribute('title', !isOn ? 'Pause monitoring' : 'Resume monitoring');
            if (statusBadge) {
                statusBadge.textContent = !isOn ? "Active" : "Paused";
                statusBadge.className = !isOn ? "status-badge status-badge--ok" : "status-badge status-badge--paused";
            }

            showToastError(error.message || 'Error occurred. Please try again later.');

        }
    });
})();
(function normalizeAddSiteUrl() {
    // Delegated, so it also works when the add-site page is opened through Turbo.
    // Capture phase: runs before Turbo reads the form data.
    document.addEventListener("submit", (event) => {
        if (event.target.id !== "add-site-form") return;
        const urlInput = document.getElementById("url");
        if (!urlInput) return;
        const value = urlInput.value.trim();

        if (value && !/^https?:\/\//i.test(value)) {
            urlInput.value = "https://" + value;
        }
    }, true);
})();
(function updateEmptyState(){
    if (window.__updateEmptyState) return;
    window.__updateEmptyState = true;

    function checkEmpty() {
        const cards = document.querySelectorAll(".site-card");
        const visibleCount = Array.from(cards).filter(
            (card) => !card.classList.contains("is-hidden") &&
                      !card.classList.contains("is-hidden-status")
        ).length;

        const emptyBlock = document.getElementById("search-empty");
        if (emptyBlock) {
            emptyBlock.classList.toggle("is-hidden", visibleCount > 0);
        }
    }

    document.addEventListener("input", (e) => {
        if (e.target.id !== "site-search") return;
        checkEmpty();
    });

    document.addEventListener("change", (e) => {
        if (e.target.id !== "status-filter") return;
        checkEmpty();
    });
})();

// Asks for confirmation in a dialog of the page itself instead of the browser's window.confirm. Turbo calls
// it for every form with data-turbo-confirm="<question>"; the form may also set data-confirm-label (the
// text of the confirm button) and data-confirm-tone="danger" (a red button).
(function setupConfirmDialog() {
    if (window.__confirmDialogSetup || !window.Turbo) return;
    window.__confirmDialogSetup = true;

    window.Turbo.setConfirmMethod((message, form) => new Promise((resolve) => {
        const dialog = document.createElement('dialog');
        dialog.className = 'confirm-dialog';
        dialog.setAttribute('aria-labelledby', 'confirm-dialog-text');

        const text = document.createElement('p');
        text.className = 'confirm-dialog-text';
        text.id = 'confirm-dialog-text';
        text.textContent = message;

        const actions = document.createElement('div');
        actions.className = 'confirm-dialog-actions';
        const cancel = document.createElement('button');
        cancel.type = 'button';
        cancel.className = 'btn-detail';
        cancel.textContent = 'Cancel';
        const ok = document.createElement('button');
        ok.type = 'button';
        ok.className = 'btn-detail confirm-dialog-ok';
        if (form?.dataset.confirmTone === 'danger') ok.classList.add('is-danger');
        ok.textContent = form?.dataset.confirmLabel || 'Confirm';
        actions.append(cancel, ok);
        dialog.append(text, actions);

        let answer = false;
        cancel.addEventListener('click', () => dialog.close());
        ok.addEventListener('click', () => {
            answer = true;
            dialog.close();
        });
        // A click on the dimmed backdrop lands on the <dialog> itself, outside its content.
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
        // Escape closes it too ("cancel" event, then "close").
        dialog.addEventListener('close', () => {
            dialog.remove();
            resolve(answer);
        });

        document.body.appendChild(dialog);
        dialog.showModal();
        cancel.focus();   // the safe choice gets the focus, so Enter does not delete by accident
    }));
})();
