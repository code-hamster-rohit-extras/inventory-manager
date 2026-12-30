(() => {
  "use strict";

  const state = {
    viewerEmail: "",
    allowedEmails: [],
    activeOwnerId: "",
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => "\u20B9" + Number(v || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fmtQty = (v) => { const n = Number(v || 0); return Number.isInteger(n) ? String(n) : n.toFixed(2); };

  function toast(msg, isErr = false) {
    const el = $("toast");
    el.textContent = msg;
    el.style.background = isErr ? "#991b1b" : "#0f172a";
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  let loaderCount = 0;
  let loaderTimer = null;
  function showLoader(text = "Loading...", blocking = false) {
    loaderCount++;
    $("topLoader")?.classList.add("active");
    if ($("globalLoaderText")) $("globalLoaderText").textContent = text;
    if (blocking) {
      clearTimeout(loaderTimer);
      $("globalLoader")?.classList.add("open", "blocking");
    } else if (!$("globalLoader")?.classList.contains("open")) {
      clearTimeout(loaderTimer);
      loaderTimer = setTimeout(() => {
        if (loaderCount > 0) $("globalLoader")?.classList.add("open");
      }, 90);
    }
  }
  function hideLoader() {
    loaderCount = Math.max(loaderCount - 1, 0);
    if (loaderCount === 0) {
      clearTimeout(loaderTimer);
      $("topLoader")?.classList.remove("active");
      $("globalLoader")?.classList.remove("open", "blocking");
    }
  }

  async function api(url, opts = {}) {
    const method = (opts.method || "GET").toUpperCase();
    const isMut = method !== "GET" && method !== "HEAD";
    showLoader(isMut ? "Saving..." : "Loading...", isMut);
    try {
      const resp = await fetch(url, { ...opts, cache: "no-store" });
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try { detail = (await resp.json()).detail || detail; } catch { /* ignore */ }
        throw new Error(detail);
      }
      return await resp.json();
    } finally {
      hideLoader();
    }
  }

  function openModal(title, html) {
    $("modalTitle").textContent = title;
    $("modalBody").innerHTML = html;
    $("modalBackdrop").classList.add("open");
  }
  $("btnCloseModal").addEventListener("click", () => $("modalBackdrop").classList.remove("open"));
  $("modalBackdrop").addEventListener("click", (e) => { if (e.target === $("modalBackdrop")) $("modalBackdrop").classList.remove("open"); });

  function renderEmails() {
    const box = $("shEmailsList");
    if (!state.allowedEmails.length) {
      box.innerHTML = `<span class="muted">No emails added.</span>`;
      return;
    }
    box.innerHTML = state.allowedEmails.map((em, i) => `
      <span class="kv-chip" style="display:inline-flex;align-items:center;gap:6px">
        <span class="mono">${esc(em)}</span>
        <button type="button" data-rm="${i}" style="border:none;background:none;color:var(--red);cursor:pointer;font-weight:800;padding:0 2px">&times;</button>
      </span>`).join("");
    box.querySelectorAll("[data-rm]").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.allowedEmails.splice(Number(btn.dataset.rm), 1);
        renderEmails();
      })
    );
  }

  function updateVisBadge(visible) {
    const b = $("visStatusBadge");
    b.textContent = visible ? "VISIBLE" : "PRIVATE";
    b.className = `badge ${visible ? "badge-teal" : "badge-ok"}`;
  }

  async function loadSharedWithMe() {
    const res = await api("/api/sharing/available");
    const box = $("sharedListBox");
    if (!res.workspaces || !res.workspaces.length) {
      box.innerHTML = `<div class="muted">Nothing shared with <b>${esc(res.viewer_email || "you")}</b> yet.</div>`;
      return;
    }
    box.innerHTML = `<div class="grid grid-3">${res.workspaces.map((w) => `
      <div class="stat-card clickable" data-open-owner="${esc(w.owner_id)}" data-owner-name="${esc(w.business_name || w.display_name)}" data-owner-email="${esc(w.owner_email)}">
        <small>Shared</small>
        <strong style="font-size:15px">${esc(w.business_name || w.display_name)}</strong>
        <span class="stat-sub mono">${esc(w.owner_email)}</span>
      </div>`).join("")}</div>`;
    box.querySelectorAll("[data-open-owner]").forEach((card) =>
      card.addEventListener("click", () => openViewer(card.dataset.openOwner, card.dataset.ownerName, card.dataset.ownerEmail))
    );
  }

  async function loadMySharing() {
    const res = await api("/api/sharing/mine");
    $("chkVisible").checked = !!res.visible;
    $("shBizName").value = res.business_name || res.display_name || "";
    state.allowedEmails = res.allowed_emails || [];
    updateVisBadge(!!res.visible);
    renderEmails();
    if (!res.can_share) {
      $("mySharingControls").innerHTML = `<div class="banner banner-info">Only the owner can edit sharing settings.</div>`;
      return;
    }
    const existingWarn = document.getElementById("shRegWarn");
    if (existingWarn) existingWarn.remove();
    if (res.registry_ok === false && res.registry_error) {
      const warn = document.createElement("div");
      warn.id = "shRegWarn";
      warn.className = "banner banner-warn";
      warn.style.marginBottom = "12px";
      warn.textContent = res.registry_error;
      $("mySharingControls").prepend(warn);
    }
  }

  $("chkVisible").addEventListener("change", () => updateVisBadge($("chkVisible").checked));
  $("btnAddViewerEmail").addEventListener("click", () => {
    const em = $("shNewEmail").value.trim().toLowerCase();
    if (!em || !em.includes("@")) return toast("Enter a valid email.", true);
    if (!state.allowedEmails.includes(em)) state.allowedEmails.push(em);
    $("shNewEmail").value = "";
    renderEmails();
  });
  $("btnSaveSharing").addEventListener("click", async () => {
    try {
      const res = await api("/api/sharing/mine", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          visible: $("chkVisible").checked,
          business_name: $("shBizName").value.trim(),
          allowed_emails: state.allowedEmails,
        }),
      });
      state.allowedEmails = res.allowed_emails || [];
      updateVisBadge(!!res.visible);
      renderEmails();
      toast(res.visible ? "Sharing enabled" : "Workspace set to private");
    } catch (err) { toast(err.message, true); }
  });
  $("btnRefreshShared").addEventListener("click", loadSharedWithMe);

  // Viewer
  document.querySelectorAll("[data-vtab]").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-vtab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("vtab-stock").style.display = btn.dataset.vtab === "stock" ? "block" : "none";
      $("vtab-bills").style.display = btn.dataset.vtab === "bills" ? "block" : "none";
    })
  );
  $("btnViewerClose").addEventListener("click", () => { $("viewerPanel").style.display = "none"; state.activeOwnerId = ""; });
  $("btnViewerSnapHtml").addEventListener("click", () => { if (state.activeOwnerId) window.open(`/api/shared/${state.activeOwnerId}/snapshot?fmt=html`, "_blank"); });
  $("btnViewerSnapPdf").addEventListener("click", () => { if (state.activeOwnerId) window.open(`/api/shared/${state.activeOwnerId}/snapshot?fmt=pdf`, "_blank"); });
  $("btnGoogleSignInShared")?.addEventListener("click", () => showLoader("Opening Google Sign-In...", true));

  async function openViewer(ownerId, name, email) {
    state.activeOwnerId = ownerId;
    $("viewerTitle").textContent = name;
    $("viewerMeta").textContent = email;
    $("viewerPanel").style.display = "block";
    $("vStockList").innerHTML = `<div class="muted">Loading...</div>`;
    try {
      const meta = await api(`/api/shared/${ownerId}/meta`);
      $("vStockStockist").innerHTML =
        `<option value="">All Stockists</option>` +
        (meta.stockists || []).map((s) => `<option value="${s.stockist_id}">${esc(s.name)}</option>`).join("");
      await Promise.all([loadViewerStock(), loadViewerBills()]);
      $("viewerPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      toast(err.message, true);
      $("viewerPanel").style.display = "none";
    }
  }

  let vsTimer = null;
  $("vStockSearch").addEventListener("input", () => { clearTimeout(vsTimer); vsTimer = setTimeout(loadViewerStock, 200); });
  $("vStockStockist").addEventListener("change", loadViewerStock);

  async function loadViewerStock() {
    if (!state.activeOwnerId) return;
    const p = new URLSearchParams();
    if ($("vStockStockist").value) p.set("stockist_id", $("vStockStockist").value);
    if ($("vStockSearch").value.trim()) p.set("search", $("vStockSearch").value.trim());
    const groups = await api(`/api/shared/${state.activeOwnerId}/inventory?${p}`);
    if (!groups.length) { $("vStockList").innerHTML = `<div class="muted" style="padding:14px;text-align:center">No stock found.</div>`; return; }
    $("vStockList").innerHTML = groups.map((g) => `
      <div class="product-group">
        <div class="product-group-head">
          <div><h3>${esc(g.canonical_name)}</h3>${g.manufacturer ? `<span class="muted">${esc(g.manufacturer)}</span>` : ""}</div>
          <span class="badge badge-teal">Qty: ${fmtQty(g.total_available_qty)}</span>
        </div>
        <div class="product-group-body">
          ${g.lots.map((l) => `
            <div class="lot-card">
              <div class="record-card-meta">
                <div class="rc-kv"><small>Stockist</small><span>${esc(l.stockist_name)}</span></div>
                <div class="rc-kv"><small>Batch</small><span class="mono">${esc(l.batch_no || "-")}</span></div>
                <div class="rc-kv"><small>Expiry</small><span>${esc(l.expiry_norm || "-")} <span class="badge badge-${l.expiry_status.toLowerCase()}">${esc(l.expiry_status.replace("_", " "))}</span></span></div>
                <div class="rc-kv"><small>Available</small><strong>${fmtQty(l.available_qty)}</strong></div>
                <div class="rc-kv"><small>MRP</small><span>${money(l.mrp)}</span></div>
                <div class="rc-kv"><small>PTR</small><span>${money(l.sale_rate)}</span></div>
                <div class="rc-kv"><small>Origin</small><span class="small muted">${esc(l.company_name || "-")} / ${esc(l.source_bill_no || "Doc#" + l.source_doc_id)}</span></div>
              </div>
              <div class="record-card-actions">
                <button class="btn btn-sm" data-vtrace="${l.lot_id}">Trace</button>
              </div>
            </div>`).join("")}
        </div>
      </div>`).join("");
    $("vStockList").querySelectorAll("[data-vtrace]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const t = await api(`/api/shared/${state.activeOwnerId}/lots/${btn.dataset.vtrace}/trace`);
        const imgs = (t.origin_document.images || []).map((im) => `<img src="/api/shared/${state.activeOwnerId}/uploads/${esc(im.stored_rel_path)}" style="width:110px;height:110px;object-fit:cover;border-radius:8px;border:1px solid #cbd5e1">`).join("");
        openModal(t.lot.product_name, `
          <div class="grid grid-3" style="margin-bottom:10px">
            <div class="rc-kv"><small>Company</small><strong>${esc(t.origin_document.company_name || "-")}</strong></div>
            <div class="rc-kv"><small>Stockist</small><strong>${esc(t.origin_document.stockist_name)}</strong></div>
            <div class="rc-kv"><small>Bill</small><span>${esc(t.origin_document.bill_no || "-")} (${esc(t.origin_document.bill_date || "-")})</span></div>
          </div>
          ${imgs ? `<div style="display:flex;gap:8px;flex-wrap:wrap">${imgs}</div>` : `<div class="muted">No photos.</div>`}
        `);
      })
    );
  }

  async function loadViewerBills() {
    if (!state.activeOwnerId) return;
    const res = await api(`/api/shared/${state.activeOwnerId}/sales`);
    const s = res.summary;
    $("vBillStats").innerHTML = `
      <div class="stat-card"><small>Bills</small><strong>${s.count}</strong></div>
      <div class="stat-card"><small>Billed</small><strong>${money(s.total_billed)}</strong></div>
      <div class="stat-card"><small>Paid</small><strong style="color:var(--green)">${money(s.total_paid)}</strong></div>
      <div class="stat-card"><small>Due</small><strong style="color:var(--red)">${money(s.total_due)}</strong></div>
    `;
    $("vBillsList").innerHTML = res.bills.length
      ? res.bills.map((b) => `
        <div class="record-card">
          <div class="record-card-top">
            <div>
              <div class="record-card-title mono">${esc(b.bill_number)}</div>
              <div class="small muted">${esc(b.party_name)} &bull; ${esc(b.bill_date)}</div>
            </div>
            <span class="badge badge-${b.payment_status.toLowerCase()}">${esc(b.payment_status)}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Stockist</small><span>${esc(b.stockist_name)}</span></div>
            <div class="rc-kv"><small>Total</small><strong>${money(b.net_total)}</strong></div>
            <div class="rc-kv"><small>Paid</small><span>${money(b.amount_paid)}</span></div>
            <div class="rc-kv"><small>Due</small><strong>${money(b.balance_due)}</strong></div>
          </div>
          <div class="record-card-actions">
            <button class="btn btn-sm" data-vbill="${b.bill_id}">View</button>
          </div>
        </div>`).join("")
      : `<div class="muted" style="text-align:center;padding:16px">No bills.</div>`;
    $("vBillsList").querySelectorAll("[data-vbill]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const b = await api(`/api/shared/${state.activeOwnerId}/sales/${btn.dataset.vbill}`);
        openModal(b.bill_number, `
          <table class="m-tbl" style="margin-bottom:10px">
            <thead><tr><th>Product</th><th>Batch</th><th>Exp</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th class="num">Amount</th></tr></thead>
            <tbody>${(b.items || []).map((it) => `<tr>
              <td data-label="Product">${esc(it.product_name_snapshot)}</td>
              <td data-label="Batch" class="mono">${esc(it.batch_no_snapshot || "-")}</td>
              <td data-label="Exp">${esc(it.expiry_snapshot || "-")}</td>
              <td data-label="Qty" class="num">${fmtQty(it.qty)}</td>
              <td data-label="Bonus%" class="num">${it.bonus_pct || 0}%</td>
              <td data-label="MRP" class="num">${money(it.mrp_snapshot)}</td>
              <td data-label="PTR" class="num">${money(it.ptr)}</td>
              <td data-label="Amount" class="num">${money(it.line_total)}</td>
            </tr>`).join("")}</tbody>
          </table>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <strong>Total: ${money(b.net_total)} | Paid: ${money(b.amount_paid)} | Due: ${money(b.balance_due)}</strong>
            <a class="btn btn-primary btn-sm" href="/api/shared/${state.activeOwnerId}/sales/${b.bill_id}/pdf" target="_blank" rel="noopener">Open PDF</a>
          </div>
        `);
      })
    );
  }

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => { /* ignore */ });
    });
  }

  (async function boot() {
    try {
      const auth = await api("/api/auth/status");
      if (!auth.google_oauth_enabled) $("btnGoogleSignInShared").style.display = "none";
      if (!auth.authenticated || !auth.user) {
        $("viewerEmailBadge").textContent = "Signed Out";
        $("sharedAuthNotice").style.display = "block";
        return;
      }
      state.viewerEmail = auth.user.email || auth.user.username || "";
      $("viewerEmailBadge").textContent = state.viewerEmail || auth.user.display_name;
      $("sharedAppContent").style.display = "block";
      await Promise.all([loadSharedWithMe(), loadMySharing()]);
    } catch (err) {
      toast(err.message, true);
    }
  })();
})();
