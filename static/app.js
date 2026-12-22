/* Jain University Tuck Shop — Client Interactions (Vanilla JS) */

(function () {
    "use strict";

    // ---------------- Student Portal Logic ---------------- //
    const orderForm = document.getElementById("printOrderForm");
    if (orderForm) {
        const studentAuthCard = document.getElementById("studentAuthCard");
        const tabRegisterBtn = document.getElementById("tabRegisterBtn");
        const tabQuickBtn = document.getElementById("tabQuickBtn");
        const registerLoginForm = document.getElementById("registerLoginForm");
        const quickLoginForm = document.getElementById("quickLoginForm");
        const usnInput = document.getElementById("usn");
        const quickUsnInput = document.getElementById("quick_usn");
        const usnFlagAlert = document.getElementById("usnFlagAlert");
        const loginRequiredAlert = document.getElementById("loginRequiredAlert");

        const pdfInput = document.getElementById("pdf_file");
        const fileInfoPanel = document.getElementById("fileInfoPanel");
        const fileNameBadge = document.getElementById("fileNameBadge");
        const fileSizeBadge = document.getElementById("fileSizeBadge");
        const fileDetectStatus = document.getElementById("fileDetectStatus");
        const pageCountInput = document.getElementById("page_count");
        const pageCountHint = document.getElementById("pageCountHint");
        const copiesInput = document.getElementById("copies");
        const finishingSelect = document.getElementById("finishing");
        const printTypeRadios = orderForm.querySelectorAll('input[name="print_type"]');
        const sidesRadios = orderForm.querySelectorAll('input[name="sides"]');
        const paymentRadios = orderForm.querySelectorAll('input[name="payment_method"]');
        const payOnlineRadio = document.getElementById("payOnlineRadio");
        const payCounterRadio = document.getElementById("payCounterRadio");
        const payCounterLabel = document.getElementById("payCounterLabel");
        const counterWarningBox = document.getElementById("counterWarningBox");
        const submitOrderBtn = document.getElementById("submitOrderBtn");

        const costBreakdownText = document.getElementById("costBreakdownText");
        const costTotalDisplay = document.getElementById("costTotalDisplay");

        const upiModal = document.getElementById("upiModal");
        const closeUpiModal = document.getElementById("closeUpiModal");
        const cancelUpiBtn = document.getElementById("cancelUpiBtn");
        const confirmQrUpiBtn = document.getElementById("confirmQrUpiBtn");
        const simulateUpiBtn = document.getElementById("simulateUpiBtn");
        const upiQrImg = document.getElementById("upiQrImg");
        const modalUsn = document.getElementById("modalUsn");
        const modalAmount = document.getElementById("modalAmount");
        const modalUpiRef = document.getElementById("modalUpiRef");
        const upiConfirmedInput = document.getElementById("upiConfirmedInput");
        const upiTxnRefInput = document.getElementById("upiTxnRefInput");

        const isLoggedIn = orderForm.dataset.loggedIn === "1";
        let isUsnFlagged = orderForm.dataset.studentFlagged === "1";

        function formatRupees(val) {
            return Number.isInteger(val) ? String(val) : val.toFixed(2);
        }

        function activeUsn() {
            if (isLoggedIn && orderForm.dataset.studentUsn) {
                return orderForm.dataset.studentUsn.trim().toUpperCase();
            }
            if (usnInput && usnInput.value.trim()) {
                return usnInput.value.trim().toUpperCase();
            }
            if (quickUsnInput && quickUsnInput.value.trim()) {
                return quickUsnInput.value.trim().toUpperCase();
            }
            return "";
        }

        function applyFlagLockout() {
            if (isUsnFlagged) {
                payCounterRadio.disabled = true;
                payCounterLabel.classList.add("payment-disabled");
                payOnlineRadio.checked = true;
            } else {
                payCounterRadio.disabled = false;
                payCounterLabel.classList.remove("payment-disabled");
            }
            syncPaymentUI();
        }

        function computeTotal() {
            const pages = Math.max(1, parseInt(pageCountInput.value, 10) || 1);
            const copies = Math.min(50, Math.max(1, parseInt(copiesInput.value, 10) || 1));
            const selectedType = orderForm.querySelector('input[name="print_type"]:checked');
            const selectedSides = orderForm.querySelector('input[name="sides"]:checked');
            const isColor = selectedType && selectedType.value === "color";
            const isDouble = selectedSides && selectedSides.value === "double";

            const rate = isColor ? (isDouble ? 4 : 5) : (isDouble ? 1.5 : 2);
            const finishing = finishingSelect.value;
            const bindingFee = finishing === "spiral" ? 20 * copies : 0;
            const printCost = Math.round(pages * copies * rate * 100) / 100;
            const total = Math.round((printCost + bindingFee) * 100) / 100;

            let summary = `${pages} page${pages > 1 ? "s" : ""} × ${copies} cop${copies > 1 ? "ies" : "y"} × ₹${formatRupees(rate)} (${isDouble ? "double-sided" : "single-sided"})`;
            if (bindingFee > 0) {
                summary += ` + ₹${formatRupees(bindingFee)} spiral binding`;
            }
            summary += ` = ₹${formatRupees(total)}`;
            costBreakdownText.textContent = summary;
            costTotalDisplay.textContent = `₹${formatRupees(total)}`;
            return total;
        }

        function syncPaymentUI() {
            const selectedMethod = orderForm.querySelector('input[name="payment_method"]:checked');
            const isCounter = selectedMethod && selectedMethod.value === "pay_at_counter";

            if (isCounter) {
                counterWarningBox.classList.remove("hidden");
                submitOrderBtn.textContent = "Submit Pay-at-Counter Order";
            } else {
                counterWarningBox.classList.add("hidden");
                submitOrderBtn.textContent = "Proceed to UPI Payment & Submit";
            }
        }

        async function checkUsnFlag(rawVal) {
            const cleanUsn = (rawVal || "").trim().toUpperCase();
            if (!usnFlagAlert) return;

            if (cleanUsn.length < 10) {
                usnFlagAlert.classList.add("hidden");
                isUsnFlagged = false;
                applyFlagLockout();
                return;
            }

            try {
                const res = await fetch(`/api/check-usn?usn=${encodeURIComponent(cleanUsn)}`);
                if (!res.ok) return;
                const data = await res.json();

                if (data.is_flagged) {
                    isUsnFlagged = true;
                    usnFlagAlert.innerHTML =
                        `<strong>USN Flagged (${data.active_no_shows} No-Show):</strong> ` +
                        `USN <code>${data.usn}</code> has ₹${data.unpaid_dues} in uncollected orders ` +
                        `(Code: ${data.no_show_codes.join(", ")}). <strong>Pay at Counter is disabled</strong> until cleared by staff. ` +
                        `You can still place prepaid orders using Pay Now (UPI).`;
                    usnFlagAlert.classList.remove("hidden");
                } else {
                    isUsnFlagged = false;
                    usnFlagAlert.classList.add("hidden");
                }
                applyFlagLockout();
            } catch (_) {
                // Server enforces flag rules on submit.
            }
        }

        async function inspectSelectedPdf() {
            const file = pdfInput.files && pdfInput.files[0];
            if (!file) {
                fileInfoPanel.classList.add("hidden");
                return;
            }

            const sizeMB = file.size / (1024 * 1024);
            const sizeLabel = sizeMB >= 1
                ? `${sizeMB.toFixed(2)} MB`
                : `${(file.size / 1024).toFixed(1)} KB`;

            fileNameBadge.textContent = file.name;
            fileSizeBadge.textContent = sizeLabel;
            fileInfoPanel.classList.remove("hidden");

            if (!file.name.toLowerCase().endsWith(".pdf")) {
                fileDetectStatus.textContent = "Invalid file: .pdf required";
                fileDetectStatus.className = "badge badge-red";
                fileDetectStatus.classList.remove("hidden");
                return;
            }
            if (file.size > 20 * 1024 * 1024) {
                fileDetectStatus.textContent = "Exceeds 20 MB limit";
                fileDetectStatus.className = "badge badge-red";
                fileDetectStatus.classList.remove("hidden");
                return;
            }

            fileDetectStatus.textContent = "Inspecting pages...";
            fileDetectStatus.className = "badge badge-orange";
            fileDetectStatus.classList.remove("hidden");

            const fd = new FormData();
            fd.append("pdf_file", file);

            try {
                const res = await fetch("/api/inspect-pdf", { method: "POST", body: fd });
                const data = await res.json();
                if (!res.ok) {
                    fileDetectStatus.textContent = data.error || "Invalid PDF";
                    fileDetectStatus.className = "badge badge-red";
                    return;
                }
                if (data.auto_detected && data.pages) {
                    pageCountInput.value = data.pages;
                    fileDetectStatus.textContent = `${data.pages} page${data.pages > 1 ? "s" : ""} detected`;
                    fileDetectStatus.className = "badge badge-blue";
                    pageCountHint.textContent = "Auto-detected from PDF (you can adjust if printing a subset)";
                } else {
                    fileDetectStatus.textContent = "Enter page count manually";
                    fileDetectStatus.className = "badge badge-orange";
                    pageCountHint.textContent = "Could not auto-detect pages; please enter total pages manually.";
                }
                computeTotal();
            } catch (_) {
                fileDetectStatus.textContent = "Verify page count manually";
                fileDetectStatus.className = "badge badge-orange";
            }
        }

        function openUpiConfirmation() {
            const total = computeTotal();
            const usn = activeUsn();
            modalUsn.textContent = usn || "-";
            modalAmount.textContent = `₹${formatRupees(total)}`;
            upiQrImg.src = `/api/upi-qr.svg?amount=${encodeURIComponent(formatRupees(total))}&usn=${encodeURIComponent(usn)}&_=${Date.now()}`;
            upiModal.classList.remove("hidden");
        }

        function closeModal() {
            upiModal.classList.add("hidden");
        }

        // Student Auth Tab Switching
        if (tabRegisterBtn && tabQuickBtn && registerLoginForm && quickLoginForm) {
            tabRegisterBtn.addEventListener("click", function () {
                tabRegisterBtn.classList.add("active");
                tabQuickBtn.classList.remove("active");
                registerLoginForm.classList.remove("hidden");
                quickLoginForm.classList.add("hidden");
            });
            tabQuickBtn.addEventListener("click", function () {
                tabQuickBtn.classList.add("active");
                tabRegisterBtn.classList.remove("active");
                quickLoginForm.classList.remove("hidden");
                registerLoginForm.classList.add("hidden");
            });
        }

        [usnInput, quickUsnInput].forEach(function (inp) {
            if (!inp) return;
            inp.addEventListener("blur", function () {
                this.value = this.value.trim().toUpperCase();
                checkUsnFlag(this.value);
            });
            inp.addEventListener("input", function () {
                const upper = this.value.toUpperCase();
                if (this.value !== upper) this.value = upper;
                if (upper.trim().length >= 10) {
                    checkUsnFlag(upper);
                }
            });
        });

        pdfInput.addEventListener("change", inspectSelectedPdf);
        pageCountInput.addEventListener("input", computeTotal);
        copiesInput.addEventListener("input", computeTotal);
        finishingSelect.addEventListener("change", computeTotal);
        printTypeRadios.forEach((r) => r.addEventListener("change", computeTotal));
        sidesRadios.forEach((r) => r.addEventListener("change", computeTotal));
        paymentRadios.forEach((r) => r.addEventListener("change", syncPaymentUI));

        closeUpiModal.addEventListener("click", closeModal);
        cancelUpiBtn.addEventListener("click", closeModal);

        confirmQrUpiBtn.addEventListener("click", function () {
            const enteredRef = modalUpiRef.value.trim().toUpperCase();
            upiConfirmedInput.value = "1";
            upiTxnRefInput.value = enteredRef || ("QRUPI" + Math.floor(100000 + Math.random() * 900000));
            closeModal();
            orderForm.submit();
        });

        simulateUpiBtn.addEventListener("click", function () {
            upiConfirmedInput.value = "1";
            upiTxnRefInput.value = "SIMUPI" + Math.floor(100000 + Math.random() * 900000);
            closeModal();
            orderForm.submit();
        });

        orderForm.addEventListener("submit", function (event) {
            if (!isLoggedIn) {
                event.preventDefault();
                if (loginRequiredAlert) loginRequiredAlert.classList.remove("hidden");
                if (studentAuthCard) studentAuthCard.scrollIntoView({ behavior: "smooth", block: "center" });
                if (usnInput && !registerLoginForm.classList.contains("hidden")) {
                    usnInput.focus();
                } else if (quickUsnInput) {
                    quickUsnInput.focus();
                }
                return;
            }
            if (!orderForm.checkValidity()) {
                return;
            }
            const selectedMethod = orderForm.querySelector('input[name="payment_method"]:checked');
            if (isUsnFlagged && selectedMethod && selectedMethod.value === "pay_at_counter") {
                event.preventDefault();
                payOnlineRadio.checked = true;
                syncPaymentUI();
                return;
            }
            if (selectedMethod && selectedMethod.value === "online_upi" && upiConfirmedInput.value !== "1") {
                event.preventDefault();
                openUpiConfirmation();
            }
        });

        computeTotal();
        applyFlagLockout();
    }

    // ---------------- Staff Dashboard Auto-Refresh ---------------- //
    const toggleRefreshBtn = document.getElementById("toggleAutoRefreshBtn");
    if (toggleRefreshBtn) {
        let refreshTimer = null;

        function startRefresh() {
            stopRefresh();
            refreshTimer = setInterval(function () {
                const activeEl = document.activeElement;
                const isTyping = activeEl && (activeEl.tagName === "INPUT" || activeEl.tagName === "TEXTAREA");
                if (!isTyping) {
                    window.location.reload();
                }
            }, 15000);
        }

        function stopRefresh() {
            if (refreshTimer) {
                clearInterval(refreshTimer);
                refreshTimer = null;
            }
        }

        const savedPref = sessionStorage.getItem("staffAutoRefresh");
        if (savedPref === "0") {
            toggleRefreshBtn.dataset.enabled = "0";
            toggleRefreshBtn.textContent = "Auto-Refresh: OFF";
        } else {
            startRefresh();
        }

        toggleRefreshBtn.addEventListener("click", function () {
            const isEnabled = toggleRefreshBtn.dataset.enabled === "1";
            if (isEnabled) {
                toggleRefreshBtn.dataset.enabled = "0";
                toggleRefreshBtn.textContent = "Auto-Refresh: OFF";
                sessionStorage.setItem("staffAutoRefresh", "0");
                stopRefresh();
            } else {
                toggleRefreshBtn.dataset.enabled = "1";
                toggleRefreshBtn.textContent = "Auto-Refresh: ON (15s)";
                sessionStorage.setItem("staffAutoRefresh", "1");
                startRefresh();
            }
        });
    }

    // ---------------- Owner Dashboard: 1-Click PDF Browser Print ---------------- //
    const printButtons = document.querySelectorAll(".js-print-pdf");
    if (printButtons.length > 0) {
        let activePrintFrame = null;

        printButtons.forEach(function (btn) {
            btn.addEventListener("click", function () {
                const pdfUrl = btn.dataset.pdfUrl;
                if (!pdfUrl) return;

                const originalText = btn.textContent;
                btn.disabled = true;
                btn.textContent = "Opening Print...";

                if (activePrintFrame && activePrintFrame.parentNode) {
                    activePrintFrame.parentNode.removeChild(activePrintFrame);
                }

                const iframe = document.createElement("iframe");
                iframe.style.position = "fixed";
                iframe.style.right = "0";
                iframe.style.bottom = "0";
                iframe.style.width = "0";
                iframe.style.height = "0";
                iframe.style.border = "0";
                iframe.setAttribute("aria-hidden", "true");
                activePrintFrame = iframe;

                let handled = false;
                const fallbackTimer = setTimeout(function () {
                    if (!handled) {
                        handled = true;
                        btn.disabled = false;
                        btn.textContent = originalText;
                        window.open(pdfUrl, "_blank", "noopener");
                    }
                }, 5000);

                iframe.addEventListener("load", function () {
                    if (handled) return;
                    handled = true;
                    clearTimeout(fallbackTimer);
                    btn.disabled = false;
                    btn.textContent = originalText;
                    try {
                        iframe.contentWindow.focus();
                        iframe.contentWindow.print();
                    } catch (_) {
                        window.open(pdfUrl, "_blank", "noopener");
                    }
                });

                iframe.src = pdfUrl;
                document.body.appendChild(iframe);
            });
        });
    }

    // ---------------- Owner Dashboard: Printer Protocol Port Sync & Live Check ---------------- //
    const protocolSelect = document.getElementById("protocol");
    const printerPortInput = document.getElementById("printer_port");
    if (protocolSelect && printerPortInput) {
        protocolSelect.addEventListener("change", function () {
            if (this.value === "ipp" && (printerPortInput.value === "9100" || !printerPortInput.value)) {
                printerPortInput.value = "631";
            } else if (this.value === "raw_9100" && (printerPortInput.value === "631" || !printerPortInput.value)) {
                printerPortInput.value = "9100";
            }
        });
    }

    const checkPrinterBtn = document.getElementById("checkPrinterNowBtn");
    const printerBadge = document.getElementById("printerStatusBadge");
    const printerDetail = document.getElementById("printerStatusDetail");
    if (checkPrinterBtn && printerBadge && printerDetail) {
        checkPrinterBtn.addEventListener("click", async function () {
            checkPrinterBtn.disabled = true;
            checkPrinterBtn.textContent = "Checking...";
            try {
                const res = await fetch("/api/printer-status?live=1");
                if (res.ok) {
                    const data = await res.json();
                    printerBadge.className = "badge " + (data.badge_class || "badge-neutral");
                    printerBadge.textContent = data.label || data.status || "Checked";
                    printerDetail.textContent = data.message || "";
                }
            } catch (_) {
                printerDetail.textContent = "Could not reach server to check printer.";
            } finally {
                checkPrinterBtn.disabled = false;
                checkPrinterBtn.textContent = "Check Now";
            }
        });
    }
})();
