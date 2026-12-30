(() => {
  "use strict";

  const state = {
    auth: { user: null, allow_signup: true, legacy_passcode_available: false },
    meta: { companies: [], stockists: [], parties: [], products: [], settings: {} },
    selectedFiles: [],
    stagedImages: [],
    reviewMode: "AI",
    reviewMeta: { ai_provider: "", ai_model: "", raw_ai_json: "", extra_fields: {} },
    inventoryGroups: [],
    stockistLots: [],
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => "\u20B9" + Number(v || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fmtQty = (v) => {
    const n = Number(v || 0);
    return Number.isInteger(n) ? String(n) : n.toFixed(2);
  };
  const todayISO = () => new Date().toISOString().slice(0, 10);

  function calcLine(qty, ptr, bonusPct, discPct, gstPct) {
    const gross = qty * ptr;
    const bonusAmt = gross * (bonusPct / 100);
    const afterBonus = gross - bonusAmt;
    const discAmt = afterBonus * (discPct / 100);
    const taxable = afterBonus - discAmt;
    const taxAmt = taxable * (gstPct / 100);
    return { gross, bonusAmt, discAmt, taxAmt, total: taxable + taxAmt };
  }

  function toast(msg, isErr = false) {
    const el = $("toast");
    el.textContent = msg;
    el.style.background = isErr ? "#991b1b" : "#0f172a";
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, opts);
    if (resp.status === 401 && !url.startsWith("/api/auth/")) {
      $("lockOverlay").classList.add("open");
      throw new Error("Please sign in first.");
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        detail = j.detail || detail;
      } catch {
        detail = await resp.text().catch(() => detail);
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  function openModal(title, htmlContent) {
    $("modalTitle").textContent = title;
    $("modalBody").innerHTML = htmlContent;
    $("modalBackdrop").classList.add("open");
  }
  function closeModal() {
    $("modalBackdrop").classList.remove("open");
  }
  $("btnCloseModal").addEventListener("click", closeModal);
  $("modalBackdrop").addEventListener("click", (e) => {
    if (e.target === $("modalBackdrop")) closeModal();
  });

  function showLightbox(url) {
    openModal("Original Photo", `<img class="lightbox-img" src="${esc(url)}" alt="Bill Photo">`);
  }
  window.__lightbox = showLightbox;

  // ---------- Tab Navigation ----------
  function switchTab(tab) {
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    document.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (tab === "stock") loadInventory();
    if (tab === "newbill") prepareNewBillTab();
    if (tab === "register") loadRegister();
    if (tab === "settings") loadSettingsAndHealth();
    if (tab === "intake") { loadIntakeHistory(); loadHomeKpis(); }
  }
  document.querySelectorAll("[data-tab]").forEach((btn) =>
    btn.addEventListener("click", () => switchTab(btn.dataset.tab))
  );
  document.querySelectorAll("[data-jump]").forEach((card) =>
    card.addEventListener("click", () => switchTab(card.dataset.jump))
  );

  function updateStepper(stage) {
    const s1 = $("step1"), s2 = $("step2"), s3 = $("step3");
    if (!s1 || !s2 || !s3) return;
    [s1, s2, s3].forEach((el) => el.classList.remove("active", "done"));
    if (stage === 1) s1.classList.add("active");
    else if (stage === 2) { s1.classList.add("done"); s2.classList.add("active"); }
    else if (stage === 3) { s1.classList.add("done"); s2.classList.add("done"); s3.classList.add("active"); }
  }

  async function loadHomeKpis() {
    try {
      const h = await api("/api/health");
      const st = h.stats || {};
      $("kpiProducts").textContent = st.active_products ?? 0;
      $("kpiBills").textContent = st.sales_count ?? 0;
      $("kpiBilled").textContent = money(st.total_billed || 0);
      $("kpiDue").textContent = money(st.total_due || 0);
      if (h.storage) renderSyncPill(h.storage);
    } catch { /* transient */ }
  }

  // ---------- Meta / Autocomplete ----------
  async function loadMeta() {
    state.meta = await api("/api/meta");
    const fillDl = (id, arr, key = "name") => {
      $(id).innerHTML = (arr || []).map((x) => `<option value="${esc(x[key])}">`).join("");
    };
    fillDl("dlCompanies", state.meta.companies);
    fillDl("dlStockists", state.meta.stockists);
    fillDl("dlParties", state.meta.parties);
    fillDl("dlProducts", state.meta.products, "canonical_name");

    const stockistOpts = (allLabel) =>
      `<option value="">${allLabel}</option>` +
      (state.meta.stockists || []).map((s) => `<option value="${s.stockist_id}">${esc(s.name)}</option>`).join("");
    const curStk = $("stockStockistFilter").value;
    $("stockStockistFilter").innerHTML = stockistOpts("All Stockists");
    $("stockStockistFilter").value = curStk;

    const curNbStk = $("nbStockist").value;
    $("nbStockist").innerHTML = stockistOpts("Select Stockist...");
    $("nbStockist").value = curNbStk;

    const curRegStk = $("regStockist").value;
    $("regStockist").innerHTML = stockistOpts("All Stockists");
    $("regStockist").value = curRegStk;

    const curRegPty = $("regParty").value;
    $("regParty").innerHTML =
      `<option value="">All Parties</option>` +
      (state.meta.parties || []).map((p) => `<option value="${p.party_id}">${esc(p.name)}</option>`).join("");
    $("regParty").value = curRegPty;

    const s = state.meta.settings || {};
    $("setBizName").value = s.business_name || "";
    $("setBizPhone").value = s.business_phone || "";
    $("setBizAddr").value = s.business_address || "";
    $("setFooter").value = s.payment_footer || "";
  }

  // ---------- TAB 1: INTAKE (Company -> Stockist) ----------
  function renderSelectedThumbs() {
    const box = $("selectedThumbs");
    box.innerHTML = "";
    state.selectedFiles.forEach((file, idx) => {
      const url = URL.createObjectURL(file);
      const div = document.createElement("div");
      div.className = "thumb-item";
      div.innerHTML = `<img src="${url}" alt="selected photo"><button type="button" title="Remove">&times;</button>`;
      div.querySelector("img").addEventListener("click", () => showLightbox(url));
      div.querySelector("button").addEventListener("click", () => {
        state.selectedFiles.splice(idx, 1);
        renderSelectedThumbs();
      });
      box.appendChild(div);
    });
    const has = state.selectedFiles.length > 0;
    $("btnExtractAI").disabled = !has;
    $("btnClearPhotos").style.display = has ? "inline-flex" : "none";
    updateStepper($("reviewCard").style.display === "block" ? 3 : (has ? 2 : 1));
  }

  const dropZone = $("uploadDropZone");
  if (dropZone) {
    ["dragenter", "dragover"].forEach((ev) => dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.add("dragover"); }));
    ["dragleave", "drop"].forEach((ev) => dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.remove("dragover"); }));
    dropZone.addEventListener("drop", (e) => { if (e.dataTransfer?.files) addFiles(e.dataTransfer.files); });
  }

  function addFiles(fileList) {
    for (const f of fileList) {
      if (f.type.startsWith("image/")) state.selectedFiles.push(f);
    }
    renderSelectedThumbs();
  }
  $("cameraInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("galleryInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("btnClearPhotos").addEventListener("click", () => {
    state.selectedFiles = [];
    renderSelectedThumbs();
    $("extractStatus").textContent = "";
  });

  function compressImage(file, maxDim = 1600, quality = 0.84) {
    return new Promise((resolve) => {
      const img = new Image();
      const objUrl = URL.createObjectURL(file);
      img.onload = () => {
        URL.revokeObjectURL(objUrl);
        let { width, height } = img;
        if (Math.max(width, height) > maxDim) {
          const scale = maxDim / Math.max(width, height);
          width = Math.round(width * scale);
          height = Math.round(height * scale);
        }
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        canvas.getContext("2d").drawImage(img, 0, 0, width, height);
        canvas.toBlob(
          (blob) => {
            if (!blob) return resolve(file);
            const cleanName = (file.name || "photo.jpg").replace(/\.[^.]+$/, "") + ".jpg";
            resolve(new File([blob], cleanName, { type: "image/jpeg" }));
          },
          "image/jpeg",
          quality
        );
      };
      img.onerror = () => { URL.revokeObjectURL(objUrl); resolve(file); };
      img.src = objUrl;
    });
  }

  $("btnExtractAI").addEventListener("click", async () => {
    if (!state.selectedFiles.length) return;
    const btn = $("btnExtractAI");
    btn.disabled = true;
    const orig = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span> Reading ${state.selectedFiles.length} photo(s)...`;
    $("extractStatus").textContent = "Compressing photos & extracting via Gemini Flash...";
    try {
      const fd = new FormData();
      const compressed = await Promise.all(state.selectedFiles.map((f) => compressImage(f)));
      compressed.forEach((f) => fd.append("files", f));
      const res = await api("/api/intake/extract", { method: "POST", body: fd });
      state.stagedImages = res.staged_images || [];
      state.reviewMode = "AI";
      openReviewForm(res.extracted, res.staged_images, res.duplicates || []);
      $("extractStatus").textContent = `Extracted with ${res.extracted.ai_provider}/${res.extracted.ai_model}. Please review before saving.`;
      toast("AI extraction ready — please verify!");
    } catch (err) {
      $("extractStatus").textContent = "Error: " + err.message;
      toast(err.message, true);
    } finally {
      btn.disabled = state.selectedFiles.length === 0;
      btn.innerHTML = orig;
    }
  });

  $("btnStartManual").addEventListener("click", () => {
    state.stagedImages = [];
    state.reviewMode = "MANUAL";
    openReviewForm({
      company_name: "", stockist_name: "", bill_no: "", bill_date: todayISO(), document_type: "manual",
      grand_total: 0, notes: "", extra_fields: {}, review_flags: [],
      items: [{ product_name: "", batch_no: "", expiry_date: "", qty: 1, free_qty: 0, purchase_rate: 0, mrp: 0, sale_rate: 0, discount_pct: 0, gst_pct: 0, line_total: 0, confidence: "high", warnings: [], extra_fields: {} }],
    }, [], []);
  });

  $("btnCloseReview").addEventListener("click", () => {
    $("reviewCard").style.display = "none";
    updateStepper(state.selectedFiles.length > 0 ? 2 : 1);
  });

  function openReviewForm(data, stagedImages, duplicates) {
    state.reviewMeta = {
      ai_provider: data.ai_provider || "", ai_model: data.ai_model || "",
      raw_ai_json: data.raw_ai_json || "", extra_fields: data.extra_fields || {},
    };
    $("reviewModeBadge").textContent = state.reviewMode === "AI" ? `AI • ${data.ai_model || "Gemini"}` : "MANUAL";
    $("reviewModeBadge").className = `badge ${state.reviewMode === "AI" ? "badge-ai" : "badge-manual"}`;

    const imgCol = $("reviewImagesCol");
    if (stagedImages.length > 0) {
      $("reviewLayout").classList.add("split-review");
      imgCol.style.display = "block";
      imgCol.innerHTML =
        `<div class="muted" style="margin-bottom:6px">Tap any photo to zoom:</div>` +
        stagedImages.map((img) => `<img src="${esc(img.preview_url)}" alt="source photo">`).join("");
      imgCol.querySelectorAll("img").forEach((el) => el.addEventListener("click", () => showLightbox(el.src)));
    } else {
      $("reviewLayout").classList.remove("split-review");
      imgCol.style.display = "none";
      imgCol.innerHTML = "";
    }

    const alerts = [];
    if (duplicates.length > 0) {
      alerts.push(`<div class="banner banner-warn"><strong>Possible Duplicate Bill:</strong> Bill <b>${esc(duplicates[0].bill_no)}</b> from <b>${esc(duplicates[0].company_name)}</b> (${esc(duplicates[0].bill_date)}) was already saved as Doc #${duplicates[0].doc_id}.</div>`);
    }
    (data.review_flags || []).forEach((flag) => alerts.push(`<div class="banner banner-warn">${esc(flag)}</div>`));
    $("reviewAlerts").innerHTML = alerts.join("");

    $("rvCompany").value = data.company_name || "";
    $("rvStockist").value = data.stockist_name || "";
    $("rvBillNo").value = data.bill_no || "";
    $("rvBillDate").value = data.bill_date || todayISO();
    $("rvDocType").value = data.document_type || (state.reviewMode === "MANUAL" ? "manual" : "mixed");
    $("rvGrandTotal").value = Number(data.grand_total || 0) > 0 ? data.grand_total : "";
    $("rvNotes").value = data.notes || "";

    const extraEntries = Object.entries(data.extra_fields || {});
    $("rvExtraFields").innerHTML = extraEntries.length
      ? `<span class="muted">Captured extra bill fields:</span>` + extraEntries.map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("")
      : "";

    const tbody = $("reviewItemsBody");
    tbody.innerHTML = "";
    (data.items && data.items.length ? data.items : [{}]).forEach((item) => addReviewRow(item));

    $("reviewCard").style.display = "block";
    updateStepper(3);
    $("reviewCard").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function addReviewRow(item = {}) {
    const tbody = $("reviewItemsBody");
    const tr = document.createElement("tr");
    const conf = (item.confidence || "high").toLowerCase();
    const warns = (item.warnings || []).join(" | ");
    tr.dataset.extra = JSON.stringify(item.extra_fields || {});
    tr.dataset.hsn = item.hsn_code || "";
    tr.dataset.pack = item.pack_size || "";
    tr.dataset.mfg = item.manufacturer || "";
    tr.innerHTML = `
      <td><input class="item-input wide r-name" list="dlProducts" value="${esc(item.product_name || "")}" placeholder="Product name"></td>
      <td><input class="item-input r-batch" value="${esc(item.batch_no || "")}" placeholder="Batch"></td>
      <td><input class="item-input r-exp" value="${esc(item.expiry_date || "")}" placeholder="MM/YYYY"></td>
      <td><input class="item-input narrow r-qty" type="number" step="0.01" value="${esc(item.qty ?? 1)}"></td>
      <td><input class="item-input narrow r-free" type="number" step="0.01" value="${esc(item.free_qty ?? 0)}"></td>
      <td><input class="item-input narrow r-buy" type="number" step="0.01" value="${esc(item.purchase_rate ?? 0)}"></td>
      <td><input class="item-input narrow r-mrp" type="number" step="0.01" value="${esc(item.mrp ?? 0)}"></td>
      <td><input class="item-input narrow r-sale" type="number" step="0.01" value="${esc(item.sale_rate ?? (item.mrp || item.purchase_rate || 0))}"></td>
      <td><input class="item-input narrow r-disc" type="number" step="0.01" value="${esc(item.discount_pct ?? 0)}"></td>
      <td><input class="item-input narrow r-gst" type="number" step="0.01" value="${esc(item.gst_pct ?? 0)}"></td>
      <td><input class="item-input r-tot" type="number" step="0.01" value="${esc(item.line_total ?? 0)}"></td>
      <td><span class="badge badge-${conf}">${esc(conf)}</span>${warns ? `<div class="small" style="color:#b45309;max-width:160px">${esc(warns)}</div>` : ""}</td>
      <td><button type="button" class="btn btn-sm btn-danger r-del">&times;</button></td>
    `;
    const recalc = () => {
      const q = Number(tr.querySelector(".r-qty").value || 0);
      const r = Number(tr.querySelector(".r-buy").value || 0);
      const d = Number(tr.querySelector(".r-disc").value || 0);
      const g = Number(tr.querySelector(".r-gst").value || 0);
      if (q > 0 && r > 0) tr.querySelector(".r-tot").value = (q * r * (1 - d / 100) * (1 + g / 100)).toFixed(2);
    };
    [".r-qty", ".r-buy", ".r-disc", ".r-gst"].forEach((sel) => tr.querySelector(sel).addEventListener("input", recalc));
    tr.querySelector(".r-del").addEventListener("click", () => tr.remove());
    tbody.appendChild(tr);
  }
  $("btnAddReviewRow").addEventListener("click", () => addReviewRow({ qty: 1 }));

  $("btnCommitIntake").addEventListener("click", async () => {
    const stockist = $("rvStockist").value.trim();
    if (!stockist) return toast("Stockist name is required.", true);
    const items = [];
    document.querySelectorAll("#reviewItemsBody tr").forEach((tr) => {
      const name = tr.querySelector(".r-name").value.trim();
      if (!name) return;
      items.push({
        product_name: name, manufacturer: tr.dataset.mfg || "", hsn_code: tr.dataset.hsn || "", pack_size: tr.dataset.pack || "",
        batch_no: tr.querySelector(".r-batch").value.trim(),
        expiry_date: tr.querySelector(".r-exp").value.trim(),
        qty: Number(tr.querySelector(".r-qty").value || 0),
        free_qty: Number(tr.querySelector(".r-free").value || 0),
        purchase_rate: Number(tr.querySelector(".r-buy").value || 0),
        mrp: Number(tr.querySelector(".r-mrp").value || 0),
        sale_rate: Number(tr.querySelector(".r-sale").value || 0),
        discount_pct: Number(tr.querySelector(".r-disc").value || 0),
        gst_pct: Number(tr.querySelector(".r-gst").value || 0),
        line_total: Number(tr.querySelector(".r-tot").value || 0),
        extra_fields: JSON.parse(tr.dataset.extra || "{}"),
      });
    });
    if (!items.length) return toast("Add at least one item row.", true);

    const btn = $("btnCommitIntake");
    btn.disabled = true;
    try {
      const res = await api("/api/intake/commit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          company_name: $("rvCompany").value.trim(),
          stockist_name: stockist,
          bill_no: $("rvBillNo").value.trim(),
          bill_date: $("rvBillDate").value || todayISO(),
          document_type: $("rvDocType").value,
          entry_mode: state.reviewMode,
          ai_provider: state.reviewMeta.ai_provider,
          ai_model: state.reviewMeta.ai_model,
          grand_total: Number($("rvGrandTotal").value || 0),
          notes: $("rvNotes").value.trim(),
          raw_ai_json: state.reviewMeta.raw_ai_json,
          extra_fields: state.reviewMeta.extra_fields,
          staging_tokens: state.stagedImages.map((i) => i.token),
          items,
        }),
      });
      toast(`Saved Doc #${res.doc_id} (${res.lots_created} lot(s) added)`);
      $("reviewCard").style.display = "none";
      state.selectedFiles = [];
      state.stagedImages = [];
      renderSelectedThumbs();
      $("extractStatus").textContent = "";
      updateStepper(1);
      await Promise.all([loadMeta(), loadIntakeHistory(), loadHomeKpis()]);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  async function loadIntakeHistory() {
    const docs = await api("/api/intake/documents");
    $("intakeHistoryBody").innerHTML = docs.length
      ? docs.map((d) => `
        <tr>
          <td class="mono">#${d.doc_id}</td>
          <td>${esc(d.bill_date || "-")}</td>
          <td><strong>${esc(d.company_name || "—")}</strong> &rarr; ${esc(d.stockist_name)}</td>
          <td class="mono">${esc(d.bill_no || "-")}</td>
          <td><span class="badge badge-${d.entry_mode.toLowerCase()}">${esc(d.entry_mode)}</span></td>
          <td class="num">${d.item_count}</td>
          <td class="num">${d.image_count}</td>
          <td class="num">${money(d.grand_total)}</td>
          <td><button class="btn btn-sm" data-doc="${d.doc_id}">View</button></td>
        </tr>`).join("")
      : `<tr><td colspan="9"><div class="empty-state"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg><h4>No intake documents yet</h4><p>Upload a bill photo or click Add Manually to add your first stock batch.</p></div></td></tr>`;

    $("intakeHistoryBody").querySelectorAll("[data-doc]").forEach((btn) =>
      btn.addEventListener("click", () => openDocModal(btn.dataset.doc))
    );
  }
  $("btnRefreshDocs").addEventListener("click", loadIntakeHistory);

  async function openDocModal(docId) {
    const d = await api(`/api/intake/documents/${docId}`);
    const extraChips = Object.entries(d.extra_fields || {}).map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("");
    const imgs = (d.images || []).map((im) => `<img src="/api/uploads/${esc(im.stored_rel_path)}" style="width:130px;height:130px;object-fit:cover;border-radius:10px;border:1px solid #cbd5e1;cursor:zoom-in" onclick="window.__lightbox(this.src)">`).join("");
    const rows = (d.items || []).map((it) => `<tr><td>${esc(it.product_name_raw)}</td><td class="mono">${esc(it.batch_no || "-")}</td><td>${esc(it.expiry_norm || it.expiry_raw || "-")}</td><td class="num">${fmtQty(it.qty)} (+${fmtQty(it.free_qty)})</td><td class="num">${money(it.purchase_rate)}</td><td class="num">${money(it.mrp)}</td><td class="num">${money(it.line_total)}</td></tr>`).join("");
    openModal(`Intake Doc #${d.doc_id} — ${d.bill_no || d.document_type}`, `
      <div class="grid grid-3" style="margin-bottom:10px">
        <div><small class="muted">Company</small><div><strong>${esc(d.company_name || "-")}</strong></div></div>
        <div><small class="muted">Stockist</small><div><strong>${esc(d.stockist_name)}</strong></div></div>
        <div><small class="muted">Date / Entry</small><div>${esc(d.bill_date || "-")} &bull; <span class="badge badge-${d.entry_mode.toLowerCase()}">${esc(d.entry_mode)}</span></div></div>
      </div>
      ${extraChips ? `<div class="kv-list" style="margin-bottom:10px">${extraChips}</div>` : ""}
      ${imgs ? `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px">${imgs}</div>` : ""}
      <div class="tbl-wrap"><table>
        <thead><tr><th>Product</th><th>Batch</th><th>Expiry</th><th class="num">Qty (+Free)</th><th class="num">Buy Rate</th><th class="num">MRP</th><th class="num">Total</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
    `);
  }

  // ---------- TAB 2: STOCK ----------
  let stockTimer = null;
  $("stockSearch").addEventListener("input", () => { clearTimeout(stockTimer); stockTimer = setTimeout(loadInventory, 200); });
  $("stockStockistFilter").addEventListener("change", loadInventory);
  $("stockShowZero").addEventListener("change", loadInventory);

  async function loadInventory() {
    const params = new URLSearchParams();
    if ($("stockStockistFilter").value) params.set("stockist_id", $("stockStockistFilter").value);
    if ($("stockSearch").value.trim()) params.set("search", $("stockSearch").value.trim());
    if ($("stockShowZero").checked) params.set("include_zero", "true");
    const groups = await api(`/api/inventory?${params}`);
    state.inventoryGroups = groups;

    const totalLots = groups.reduce((s, g) => s + g.variant_count, 0);
    const totalUnits = groups.reduce((s, g) => s + Number(g.total_available_qty || 0), 0);
    const totalVal = groups.reduce((s, g) => s + Number(g.total_stock_value || 0), 0);
    $("stockStats").innerHTML = `
      <div class="stat-card"><small>Products</small><strong>${groups.length}</strong></div>
      <div class="stat-card"><small>Distinct Lots (Price/Exp)</small><strong>${totalLots}</strong></div>
      <div class="stat-card"><small>Total Units Available</small><strong>${fmtQty(totalUnits)}</strong></div>
      <div class="stat-card"><small>Stock Value (Buy Rate)</small><strong>${money(totalVal)}</strong></div>
    `;

    const list = $("inventoryList");
    if (!groups.length) {
      list.innerHTML = `<div class="empty-state">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>
        <h4>No matching stock found</h4>
        <p>Add stock from the Intake tab or clear your search filters.</p>
        <button class="btn btn-primary btn-sm" id="btnGoIntakeEmpty">Go to Stock Intake</button>
      </div>`;
      $("btnGoIntakeEmpty")?.addEventListener("click", () => switchTab("intake"));
      return;
    }

    list.innerHTML = groups.map((g) => {
      const hasExpired = g.lots.some((l) => l.expiry_status === "EXPIRED");
      const hasNear = g.lots.some((l) => l.expiry_status === "NEAR_EXPIRY");
      return `
      <div class="product-group">
        <div class="product-group-head">
          <div class="prod-title-wrap">
            <span class="chev" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><path d="m6 9 6 6 6-6"/></svg></span>
            <div>
              <h3>${esc(g.canonical_name)}</h3>
              <span class="muted">${esc(g.manufacturer || "")}${g.pack_size ? " &bull; " + esc(g.pack_size) : ""}${g.hsn_code ? " &bull; HSN " + esc(g.hsn_code) : ""}</span>
            </div>
          </div>
          <div class="toolbar-group">
            ${hasExpired ? `<span class="badge badge-expired">Has Expired</span>` : (hasNear ? `<span class="badge badge-near_expiry">Near Expiry</span>` : "")}
            <span class="badge badge-unknown">${g.variant_count} lot${g.variant_count === 1 ? "" : "s"}</span>
            <span class="badge badge-teal">Total: ${fmtQty(g.total_available_qty)}</span>
          </div>
        </div>
        <div class="product-group-body">
          <div class="tbl-wrap">
            <table>
              <thead>
                <tr>
                  <th>Stockist</th>
                  <th>Batch</th>
                  <th>Expiry</th>
                  <th class="num">Buy Rate</th>
                  <th class="num">MRP</th>
                  <th class="num">PTR</th>
                  <th class="num">Avail Qty</th>
                  <th>Origin (Company / Bill)</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                ${g.lots.map((l) => `
                  <tr>
                    <td>${esc(l.stockist_name)}</td>
                    <td><span class="mono"><strong>${esc(l.batch_no || "-")}</strong></span></td>
                    <td>${esc(l.expiry_norm || l.expiry_raw || "-")} <span class="badge badge-${l.expiry_status.toLowerCase()}">${esc(l.expiry_status.replace("_", " "))}</span></td>
                    <td class="num">${money(l.purchase_rate)}</td>
                    <td class="num">${money(l.mrp)}</td>
                    <td class="num">${money(l.sale_rate)}</td>
                    <td class="num"><strong>${fmtQty(l.available_qty)}</strong></td>
                    <td class="small muted">${esc(l.company_name || "-")} &bull; ${esc(l.source_bill_no || "Doc#" + l.source_doc_id)}${l.image_count ? " &#128247;" : ""}</td>
                    <td style="white-space:nowrap">
                      <button class="btn btn-sm btn-soft" data-trace="${l.lot_id}">Trace</button>
                      <button class="btn btn-sm" data-adjust="${l.lot_id}" data-name="${esc(g.canonical_name)}" data-avail="${l.available_qty}" title="Adjust quantity">&plusmn;</button>
                    </td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>`;
    }).join("");

    list.querySelectorAll(".product-group-head").forEach((head) =>
      head.addEventListener("click", () => head.parentElement.classList.toggle("collapsed"))
    );
    list.querySelectorAll("[data-trace]").forEach((b) => b.addEventListener("click", () => openTraceModal(b.dataset.trace)));
    list.querySelectorAll("[data-adjust]").forEach((b) =>
      b.addEventListener("click", () => openAdjustModal(b.dataset.adjust, b.dataset.name, b.dataset.avail))
    );
  }

  async function openTraceModal(lotId) {
    const t = await api(`/api/lots/${lotId}/trace`);
    const { lot, origin_document: doc, forward_sales: sales, movements } = t;
    const imgs = (doc.images || []).map((im) => `<img src="/api/uploads/${esc(im.stored_rel_path)}" style="width:120px;height:120px;object-fit:cover;border-radius:10px;border:1px solid #cbd5e1;cursor:zoom-in" onclick="window.__lightbox(this.src)">`).join("");
    const extras = Object.entries({ ...(doc.extra_fields || {}), ...(lot.extra_fields || {}) })
      .map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("");

    openModal(`Lot #${lot.lot_id} Traceability — ${lot.product_name}`, `
      <div class="banner banner-info">
        <strong>Batch:</strong> ${esc(lot.batch_no || "-")} &bull;
        <strong>Expiry:</strong> ${esc(lot.expiry_norm || lot.expiry_raw || "-")} &bull;
        <strong>Buy:</strong> ${money(lot.purchase_rate)} &bull;
        <strong>MRP:</strong> ${money(lot.mrp)} &bull;
        <strong>Available:</strong> ${fmtQty(lot.available_qty)} / ${fmtQty(lot.initial_qty + lot.free_qty)}
      </div>
      <h3>Backward Origin (Company &rarr; Stockist)</h3>
      <div class="grid grid-3" style="margin-bottom:8px">
        <div><small class="muted">Company</small><div><strong>${esc(doc.company_name || "-")}</strong></div></div>
        <div><small class="muted">Stockist</small><div><strong>${esc(doc.stockist_name)}</strong></div></div>
        <div><small class="muted">Bill No. / Date</small><div>${esc(doc.bill_no || "Doc#" + doc.doc_id)} (${esc(doc.bill_date || "-")})</div></div>
        <div><small class="muted">Entry Mode</small><div><span class="badge badge-${doc.entry_mode.toLowerCase()}">${esc(doc.entry_mode)}</span> ${esc(doc.ai_model || "")}</div></div>
        <div><small class="muted">Document Type</small><div>${esc(doc.document_type)}</div></div>
        <div><small class="muted">Bill Total</small><div>${money(doc.grand_total)}</div></div>
      </div>
      ${extras ? `<div class="kv-list" style="margin-bottom:10px">${extras}</div>` : ""}
      ${imgs ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">${imgs}</div>` : `<div class="muted" style="margin-bottom:12px">No photos attached (manual entry).</div>`}

      <h3>Forward Sales (Stockist &rarr; Party)</h3>
      ${sales.length ? `<div class="tbl-wrap"><table>
        <thead><tr><th>Estimated Bill</th><th>Date</th><th>Party</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th>Status</th></tr></thead>
        <tbody>${sales.map((s) => `<tr><td class="mono">${esc(s.bill_number)}</td><td>${esc(s.bill_date)}</td><td>${esc(s.party_name)}</td><td class="num">${fmtQty(s.qty)}</td><td class="num">${s.bonus_pct || 0}%</td><td class="num">${money(s.mrp_snapshot)}</td><td class="num">${money(s.ptr)}</td><td><span class="badge badge-${s.payment_status.toLowerCase()}">${esc(s.payment_status)}</span></td></tr>`).join("")}</tbody>
      </table></div>` : `<div class="muted">Not sold yet.</div>`}

      <h3 style="margin-top:14px">Full Ledger Movements</h3>
      <div class="tbl-wrap"><table>
        <thead><tr><th>Time</th><th>Type</th><th class="num">Qty Delta</th><th>Reason</th></tr></thead>
        <tbody>${movements.map((m) => `<tr><td class="small">${esc(m.created_at.slice(0, 16).replace("T", " "))}</td><td>${esc(m.movement_type)}</td><td class="num"><strong>${m.qty_delta > 0 ? "+" : ""}${fmtQty(m.qty_delta)}</strong></td><td>${esc(m.reason)}</td></tr>`).join("")}</tbody>
      </table></div>
    `);
  }

  function openAdjustModal(lotId, name, avail) {
    openModal(`Adjust Stock — ${name} (Lot #${lotId})`, `
      <p class="muted">Current available: <strong>${fmtQty(avail)}</strong>. Use positive to add or negative to subtract (e.g. <code>-2</code>).</p>
      <div class="grid grid-2">
        <label class="field">Qty Change (+/-)<input id="adjDelta" type="number" step="0.01" placeholder="e.g. -1 or +5"></label>
        <label class="field">Reason (Required)<input id="adjReason" placeholder="Damaged / recount / sample"></label>
      </div>
      <div style="display:flex;justify-content:flex-end;margin-top:12px">
        <button class="btn btn-primary" id="btnDoAdjust">Record Adjustment</button>
      </div>
    `);
    $("btnDoAdjust").addEventListener("click", async () => {
      try {
        await api(`/api/lots/${lotId}/adjust`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ qty_delta: Number($("adjDelta").value), reason: $("adjReason").value }),
        });
        toast("Stock adjustment recorded.");
        closeModal();
        loadInventory();
      } catch (err) { toast(err.message, true); }
    });
  }

  function snapshotUrl(fmt) {
    const s = $("stockStockistFilter").value;
    return `/api/snapshot?fmt=${fmt}${s ? `&stockist_id=${s}` : ""}`;
  }
  $("btnSnapHtml").addEventListener("click", () => (window.location = snapshotUrl("html")));
  $("btnSnapPdf").addEventListener("click", () => (window.location = snapshotUrl("pdf")));
  $("btnSnapCsv").addEventListener("click", () => (window.location = snapshotUrl("csv")));
  $("btnSnapShare").addEventListener("click", async () => {
    try {
      const blob = await (await fetch(snapshotUrl("html"))).blob();
      const file = new File([blob], `inventory_snapshot_${todayISO()}.html`, { type: "text/html" });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ title: "Inventory Snapshot", text: "Current live stock snapshot", files: [file] });
      } else {
        window.location = snapshotUrl("html");
        toast("Snapshot downloaded — attach the HTML file in WhatsApp.");
      }
    } catch (err) { if (err.name !== "AbortError") toast("Share failed: " + err.message, true); }
  });

  // ---------- TAB 3: NEW BILL (Stockist -> Party, Bonus%, MRP, PTR) ----------
  function prepareNewBillTab() {
    if (!$("nbDate").value) $("nbDate").value = todayISO();
    if ($("nbStockist").value) loadStockistLots($("nbStockist").value);
  }
  $("nbStockist").addEventListener("change", () => loadStockistLots($("nbStockist").value));

  async function loadStockistLots(stockistId) {
    state.stockistLots = [];
    $("nbItemsBody").innerHTML = "";
    $("btnAddBillLine").disabled = !stockistId;
    recalcBillTotals();
    if (!stockistId) return;
    const groups = await api(`/api/inventory?stockist_id=${stockistId}`);
    groups.forEach((g) => g.lots.forEach((l) => state.stockistLots.push({ ...l, product_name: g.canonical_name })));
    if (state.stockistLots.length) addBillLine();
    else toast("No available stock for this stockist.", true);
  }

  function buildLotOptionsHtml(lots, selectedLotId = null) {
    return lots.map((l) => `<option value="${l.lot_id}" ${Number(l.lot_id) === Number(selectedLotId) ? "selected" : ""} data-mrp="${l.mrp}" data-ptr="${l.sale_rate}" data-gst="${l.gst_pct}" data-max="${l.available_qty}">
      ${esc(l.product_name)} | B:${esc(l.batch_no || "-")} | Exp:${esc(l.expiry_norm || "-")} | Avail:${fmtQty(l.available_qty)}
    </option>`).join("");
  }

  function appendBillRow(tbody, lots, recalcFn, preset = null) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><select class="b-lot" style="min-width:230px">${buildLotOptionsHtml(lots, preset?.lot_id)}</select></td>
      <td><input class="item-input narrow b-qty" type="number" step="0.01" min="0.01" value="${esc(preset?.qty ?? 1)}"></td>
      <td><input class="item-input narrow b-bon" type="number" step="0.01" min="0" max="100" value="${esc(preset?.bonus_pct ?? 0)}" placeholder="0"></td>
      <td><input class="item-input narrow b-mrp" type="number" step="0.01" min="0" value="${esc(preset?.mrp_snapshot ?? 0)}"></td>
      <td><input class="item-input narrow b-ptr" type="number" step="0.01" min="0" value="${esc(preset?.ptr ?? 0)}"></td>
      <td><input class="item-input narrow b-disc" type="number" step="0.01" min="0" max="100" value="${esc(preset?.discount_pct ?? 0)}"></td>
      <td><input class="item-input narrow b-gst" type="number" step="0.01" min="0" value="${esc(preset?.gst_pct ?? 0)}"></td>
      <td class="num b-amt">0.00</td>
      <td><button type="button" class="btn btn-sm btn-danger b-del">&times;</button></td>
    `;
    const syncDefaults = () => {
      const opt = tr.querySelector(".b-lot").selectedOptions[0];
      if (!opt) return;
      tr.querySelector(".b-mrp").value = opt.dataset.mrp || 0;
      tr.querySelector(".b-ptr").value = opt.dataset.ptr || 0;
      tr.querySelector(".b-gst").value = opt.dataset.gst || 0;
      recalcFn();
    };
    tr.querySelector(".b-lot").addEventListener("change", syncDefaults);
    [".b-qty", ".b-bon", ".b-mrp", ".b-ptr", ".b-disc", ".b-gst"].forEach((sel) => tr.querySelector(sel).addEventListener("input", recalcFn));
    tr.querySelector(".b-del").addEventListener("click", () => { tr.remove(); recalcFn(); });
    tbody.appendChild(tr);
    if (!preset) syncDefaults();
    else recalcFn();
  }

  function addBillLine() {
    if (!state.stockistLots.length) return toast("Selected stockist has no available stock.", true);
    appendBillRow($("nbItemsBody"), state.stockistLots, recalcBillTotals);
  }
  $("btnAddBillLine").addEventListener("click", addBillLine);

  function computeTableTotals(tbodySelector) {
    let sub = 0, bon = 0, disc = 0, tax = 0;
    document.querySelectorAll(`${tbodySelector} tr`).forEach((tr) => {
      const c = calcLine(
        Number(tr.querySelector(".b-qty").value || 0),
        Number(tr.querySelector(".b-ptr").value || 0),
        Number(tr.querySelector(".b-bon").value || 0),
        Number(tr.querySelector(".b-disc").value || 0),
        Number(tr.querySelector(".b-gst").value || 0)
      );
      tr.querySelector(".b-amt").textContent = c.total.toFixed(2);
      sub += c.gross; bon += c.bonusAmt; disc += c.discAmt; tax += c.taxAmt;
    });
    return { sub, bon, disc, tax, net: sub - bon - disc + tax };
  }

  function recalcBillTotals() {
    const t = computeTableTotals("#nbItemsBody");
    $("nbSubtotal").textContent = money(t.sub);
    $("nbBonus").textContent = "- " + money(t.bon);
    $("nbDiscount").textContent = "- " + money(t.disc);
    $("nbTax").textContent = money(t.tax);
    $("nbNet").textContent = money(t.net);
  }

  function readBillRows(tbodySelector) {
    const items = [];
    document.querySelectorAll(`${tbodySelector} tr`).forEach((tr) => {
      items.push({
        lot_id: Number(tr.querySelector(".b-lot").value),
        qty: Number(tr.querySelector(".b-qty").value || 0),
        bonus_pct: Number(tr.querySelector(".b-bon").value || 0),
        mrp: Number(tr.querySelector(".b-mrp").value || 0),
        ptr: Number(tr.querySelector(".b-ptr").value || 0),
        discount_pct: Number(tr.querySelector(".b-disc").value || 0),
        gst_pct: Number(tr.querySelector(".b-gst").value || 0),
      });
    });
    return items;
  }

  $("btnCreateBill").addEventListener("click", async () => {
    const stockistId = Number($("nbStockist").value || 0);
    const partyName = $("nbParty").value.trim();
    if (!stockistId) return toast("Select a Stockist first.", true);
    if (!partyName) return toast("Enter Party name.", true);
    const items = readBillRows("#nbItemsBody");
    if (!items.length) return toast("Add at least one item.", true);

    const btn = $("btnCreateBill");
    btn.disabled = true;
    try {
      const bill = await api("/api/sales", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          stockist_id: stockistId,
          party_name: partyName,
          party_clinic: $("nbClinic").value.trim(),
          party_phone: $("nbPhone").value.trim(),
          bill_date: $("nbDate").value || todayISO(),
          amount_paid: Number($("nbPaid").value || 0),
          payment_method: $("nbPayMethod").value,
          notes: $("nbNotes").value.trim(),
          items,
        }),
      });
      toast(`Generated ${bill.bill_number} (ESTIMATED BILL)`);
      $("nbParty").value = ""; $("nbClinic").value = ""; $("nbPhone").value = "";
      $("nbPaid").value = "0"; $("nbNotes").value = "";
      await Promise.all([loadMeta(), loadStockistLots(stockistId), loadHomeKpis()]);
      openBillModal(bill);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  async function shareBillWhatsApp(bill) {
    const pdfUrl = `/api/sales/${bill.bill_id}/pdf`;
    const msg = `ESTIMATED BILL\nBill No: ${bill.bill_number}\nDate: ${bill.bill_date}\nStockist: ${bill.stockist_name}\nParty: ${bill.party_name}\nNet Payable: ${money(bill.net_total)}\nPaid: ${money(bill.amount_paid)}\nBalance Due: ${money(bill.balance_due)}\nStatus: ${bill.payment_status}`;
    try {
      const blob = await (await fetch(pdfUrl)).blob();
      const file = new File([blob], `${bill.bill_number}_ESTIMATED_BILL.pdf`, { type: "application/pdf" });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ title: `ESTIMATED BILL ${bill.bill_number}`, text: msg, files: [file] });
        return;
      }
    } catch (err) { if (err.name === "AbortError") return; }
    const a = document.createElement("a");
    a.href = pdfUrl;
    a.download = `${bill.bill_number}_ESTIMATED_BILL.pdf`;
    a.click();
    const digits = (bill.party_phone || "").replace(/\D/g, "");
    window.open(digits ? `https://wa.me/${digits}?text=${encodeURIComponent(msg)}` : `https://wa.me/?text=${encodeURIComponent(msg)}`, "_blank", "noopener");
    toast("PDF downloaded & WhatsApp opened — attach the PDF!");
  }

  // ---------- BILL MODAL: VIEW + PAYMENT LEDGER + MODIFICATION LOG + EDIT ----------
  function openBillModal(bill) {
    const revNo = Number(bill.revision_no || 1);
    const rows = (bill.items || []).map((it) => `
      <tr>
        <td>${esc(it.product_name_snapshot)}<div class="small muted">Origin: ${esc(it.source_company_name || "-")} / ${esc(it.source_bill_no || "Doc#" + it.source_doc_id)}</div></td>
        <td class="mono">${esc(it.batch_no_snapshot || "-")}</td>
        <td>${esc(it.expiry_snapshot || "-")}</td>
        <td class="num">${fmtQty(it.qty)}</td>
        <td class="num">${Number(it.bonus_pct || 0)}%</td>
        <td class="num">${money(it.mrp_snapshot)}</td>
        <td class="num">${money(it.ptr ?? it.rate)}</td>
        <td class="num">${money(it.line_total)}</td>
      </tr>`).join("");

    const payments = bill.payments || [];
    const reversedIds = new Set(payments.filter((p) => p.reverses_payment_id).map((p) => Number(p.reverses_payment_id)));
    const payRows = payments.map((p) => {
      const canRev = !bill.is_void && !p.is_reversal && Number(p.amount) > 0 && !reversedIds.has(Number(p.payment_id));
      return `<tr class="${p.is_reversal ? "rev-row" : ""}">
        <td class="mono">#${p.payment_id}</td>
        <td>${esc(p.date)}</td>
        <td>${esc(p.method || "-")}</td>
        <td class="small">${esc([p.reference, p.note].filter(Boolean).join(" — ") || "-")}</td>
        <td class="num"><strong>${p.amount >= 0 ? "" : "-"}${money(Math.abs(p.amount))}</strong></td>
        <td class="num">${money(p.running_paid)}</td>
        <td class="num">${money(p.running_due)}</td>
        <td class="small muted">${esc(p.recorded_by || "-")}</td>
        <td>${canRev ? `<button class="btn btn-sm btn-danger" data-revpay="${p.payment_id}">Rev</button>` : ""}</td>
      </tr>`;
    }).join("");

    const modLogs = (bill.modification_log || []).slice().reverse().map((m) => `
      <div class="mod-log-item">
        <div><strong>Rev #${m.revision_no}</strong> &bull; ${esc((m.modified_at || "").slice(0, 16).replace("T", " "))} &bull; by <b>${esc(m.modified_by || "Owner")}</b></div>
        <div class="muted">Reason: ${esc(m.reason)}</div>
        <ul>${(m.changes || []).map((c) => `<li>${esc(c)}</li>`).join("")}</ul>
      </div>`).join("");

    openModal(`ESTIMATED BILL — ${bill.bill_number}${revNo > 1 ? ` (Rev #${revNo})` : ""}`, `
      <div class="grid grid-4" style="margin-bottom:10px">
        <div><small class="muted">Stockist</small><div><strong>${esc(bill.stockist_name)}</strong></div></div>
        <div><small class="muted">Party (Buyer)</small><div><strong>${esc(bill.party_name)}</strong> ${esc(bill.party_clinic || "")}</div></div>
        <div><small class="muted">Bill Date</small><div>${esc(bill.bill_date)}</div></div>
        <div><small class="muted">Status / Due</small><div><span class="badge badge-${bill.payment_status.toLowerCase()}">${esc(bill.payment_status)}</span> &bull; <strong>${money(bill.balance_due)}</strong></div></div>
      </div>

      <div class="tbl-wrap" style="margin-bottom:10px"><table>
        <thead><tr><th>Product (with Origin)</th><th>Batch</th><th>Exp</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th class="num">Amount</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>

      <div class="totals-box" style="margin-bottom:12px">
        <div class="row"><span>Subtotal</span><span>${money(bill.subtotal)}</span></div>
        <div class="row"><span>Bonus Adjustment</span><span style="color:var(--green)">- ${money(bill.bonus_total || 0)}</span></div>
        <div class="row"><span>Discount</span><span>- ${money(bill.discount_total)}</span></div>
        <div class="row"><span>GST / Tax</span><span>${money(bill.tax_total)}</span></div>
        <div class="row grand"><span>Net Payable</span><span>${money(bill.net_total)}</span></div>
        <div class="row"><span>Total Paid</span><strong style="color:var(--green)">${money(bill.amount_paid)}</strong></div>
        <div class="row"><span>Balance Due</span><strong style="color:var(--red)">${money(bill.balance_due)}</strong></div>
      </div>

      <div class="toolbar-group" style="justify-content:flex-end">
        <a class="btn btn-primary btn-sm" href="/api/sales/${bill.bill_id}/pdf" target="_blank" rel="noopener">Open / Print PDF</a>
        <a class="btn btn-sm" href="/api/sales/${bill.bill_id}/pdf" download="${esc(bill.bill_number)}_ESTIMATED_BILL.pdf">Download PDF</a>
        <button class="btn btn-whatsapp btn-sm" id="btnShareWaModal">Share on WhatsApp</button>
        ${!bill.is_void ? `<button class="btn btn-soft btn-sm" id="btnEditBillModal">Edit Bill</button>` : ""}
        ${!bill.is_void ? `<button class="btn btn-danger btn-sm" id="btnVoidBill">Void</button>` : ""}
      </div>
      ${bill.is_void ? `<div class="banner banner-err" style="margin-top:10px">Voided: ${esc(bill.void_reason)}</div>` : ""}

      <div class="sec-block">
        <h3><span>Payment Ledger (Installments)</span><span class="badge badge-unknown">${payments.length} entr${payments.length === 1 ? "y" : "ies"}</span></h3>
        ${payments.length ? `<div class="tbl-wrap" style="margin-bottom:10px"><table>
          <thead><tr><th>#</th><th>Date</th><th>Method</th><th>Ref / Note</th><th class="num">Amount</th><th class="num">Paid</th><th class="num">Due</th><th>By</th><th></th></tr></thead>
          <tbody>${payRows}</tbody>
        </table></div>` : `<div class="muted" style="margin-bottom:10px">No payments recorded yet.</div>`}

        ${!bill.is_void ? `
        <div class="grid grid-4" style="background:var(--surface-alt);padding:10px;border-radius:10px;border:1px solid var(--border);align-items:end">
          <label class="field">Installment (&#8377;)<input id="payAmt" type="number" step="0.01" min="0.01" placeholder="${bill.balance_due > 0 ? bill.balance_due.toFixed(2) : "0.00"}"></label>
          <label class="field">Date<input id="payDate" type="date" value="${todayISO()}"></label>
          <label class="field">Method<select id="payMethod"><option>Cash</option><option>UPI</option><option>Bank/NEFT</option><option>Cheque</option><option>Card</option><option>Other</option></select></label>
          <label class="field">Ref / UTR<input id="payRef" placeholder="Optional"></label>
          <label class="field" style="grid-column:span 3">Note<input id="payNote" placeholder="Installment remark"></label>
          <button class="btn btn-primary" id="btnAddPayment">+ Record Payment</button>
        </div>` : ""}
      </div>

      <div class="sec-block">
        <h3><span>Modification Log</span><span class="badge badge-teal">Rev #${revNo}</span></h3>
        ${modLogs || `<div class="muted">No modifications yet — original bill (Rev #1).</div>`}
      </div>
    `);

    $("btnShareWaModal").addEventListener("click", () => shareBillWhatsApp(bill));
    $("btnEditBillModal")?.addEventListener("click", () => openEditBillModal(bill));
    $("btnAddPayment")?.addEventListener("click", async () => {
      const amt = Number($("payAmt").value || 0);
      if (amt <= 0) return toast("Enter installment amount > 0.", true);
      try {
        const updated = await api(`/api/sales/${bill.bill_id}/payments`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: amt, date: $("payDate").value, method: $("payMethod").value, reference: $("payRef").value, note: $("payNote").value }),
        });
        toast("Payment installment recorded!");
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) { toast(err.message, true); }
    });
    $("modalBody").querySelectorAll("[data-revpay]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const reason = prompt("Reason for reversing this payment entry?");
        if (!reason) return;
        try {
          const updated = await api(`/api/sales/${bill.bill_id}/payments/${btn.dataset.revpay}/reverse`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reason }),
          });
          toast("Payment entry reversed in ledger.");
          openBillModal(updated);
          loadRegister();
          loadHomeKpis();
        } catch (err) { toast(err.message, true); }
      })
    );
    $("btnVoidBill")?.addEventListener("click", async () => {
      const reason = prompt("Reason for voiding this bill? (Stock returns to exact lots)");
      if (!reason) return;
      try {
        const updated = await api(`/api/sales/${bill.bill_id}/void`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason }),
        });
        toast("Bill voided & stock restored.");
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) { toast(err.message, true); }
    });
  }

  async function openEditBillModal(bill) {
    // Load available lots for this stockist (including 0-stock so existing lots on this bill are always selectable!)
    const groups = await api(`/api/inventory?stockist_id=${bill.stockist_id}&include_zero=true`);
    const lotMap = new Map();
    groups.forEach((g) => g.lots.forEach((l) => lotMap.set(Number(l.lot_id), { ...l, product_name: g.canonical_name })));
    const allLots = Array.from(lotMap.values());

    openModal(`Edit Bill — ${bill.bill_number} (Creates Rev #${Number(bill.revision_no || 1) + 1})`, `
      <div class="banner banner-info">All changes are saved with a permanent audit entry inside the bill's Modification Log, and stock adjusts automatically.</div>
      <div class="grid grid-3" style="margin-bottom:10px">
        <label class="field">Party Name<input id="edParty" list="dlParties" value="${esc(bill.party_name)}"></label>
        <label class="field">Clinic / Business<input id="edClinic" value="${esc(bill.party_clinic || "")}"></label>
        <label class="field">Party Phone<input id="edPhone" value="${esc(bill.party_phone || "")}"></label>
        <label class="field">Bill Date<input id="edDate" type="date" value="${esc(bill.bill_date)}"></label>
        <label class="field" style="grid-column:span 2">Notes<input id="edNotes" value="${esc(bill.notes || "")}"></label>
      </div>
      <div class="toolbar">
        <strong>Bill Line Items</strong>
        <button class="btn btn-sm btn-soft" id="btnEdAddRow">+ Add Row</button>
      </div>
      <div class="tbl-wrap" style="margin-bottom:12px"><table>
        <thead><tr><th style="min-width:220px">Product / Lot</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th class="num">Disc%</th><th class="num">GST%</th><th class="num">Amount</th><th></th></tr></thead>
        <tbody id="edItemsBody"></tbody>
      </table></div>
      <div class="totals-box" style="margin-bottom:12px">
        <div class="row"><span>Subtotal</span><strong id="edSub">&#8377;0.00</strong></div>
        <div class="row"><span>Bonus</span><span id="edBon" style="color:var(--green)">- &#8377;0.00</span></div>
        <div class="row"><span>Discount</span><span id="edDisc">- &#8377;0.00</span></div>
        <div class="row"><span>GST / Tax</span><span id="edTax">&#8377;0.00</span></div>
        <div class="row grand"><span>New Net Payable</span><span id="edNet">&#8377;0.00</span></div>
      </div>
      <label class="field" style="margin-bottom:12px">Reason for Modification (Required) *
        <input id="edReason" placeholder="e.g. Updated bonus%, corrected qty, changed party phone">
      </label>
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button class="btn" id="btnEdCancel">Cancel</button>
        <button class="btn btn-primary" id="btnEdSave">Save Revision &amp; Update PDF</button>
      </div>
    `);

    const recalcEd = () => {
      const t = computeTableTotals("#edItemsBody");
      $("edSub").textContent = money(t.sub);
      $("edBon").textContent = "- " + money(t.bon);
      $("edDisc").textContent = "- " + money(t.disc);
      $("edTax").textContent = money(t.tax);
      $("edNet").textContent = money(t.net);
    };
    (bill.items || []).forEach((it) => appendBillRow($("edItemsBody"), allLots, recalcEd, it));
    $("btnEdAddRow").addEventListener("click", () => appendBillRow($("edItemsBody"), allLots, recalcEd));
    $("btnEdCancel").addEventListener("click", () => openBillModal(bill));
    $("btnEdSave").addEventListener("click", async () => {
      const reason = $("edReason").value.trim();
      if (!reason) return toast("Please enter a modification reason.", true);
      const items = readBillRows("#edItemsBody");
      if (!items.length) return toast("Bill must have at least one item.", true);
      $("btnEdSave").disabled = true;
      try {
        const updated = await api(`/api/sales/${bill.bill_id}`, {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            party_name: $("edParty").value.trim(),
            party_clinic: $("edClinic").value.trim(),
            party_phone: $("edPhone").value.trim(),
            bill_date: $("edDate").value,
            notes: $("edNotes").value,
            reason, items,
          }),
        });
        toast(`Saved ${updated.bill_number} (Rev #${updated.revision_no})`);
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) {
        toast(err.message, true);
        $("btnEdSave").disabled = false;
      }
    });
  }

  // ---------- TAB 4: REGISTER ----------
  function regQuery() {
    const p = new URLSearchParams();
    if ($("regStockist").value) p.set("stockist_id", $("regStockist").value);
    if ($("regParty").value) p.set("party_id", $("regParty").value);
    if ($("regStatus").value) p.set("status", $("regStatus").value);
    if ($("regFrom").value) p.set("date_from", $("regFrom").value);
    if ($("regTo").value) p.set("date_to", $("regTo").value);
    if ($("regSearch").value.trim()) p.set("search", $("regSearch").value.trim());
    return p.toString();
  }
  async function loadRegister() {
    const res = await api(`/api/sales?${regQuery()}`);
    const s = res.summary;
    $("regStats").innerHTML = `
      <div class="stat-card"><small>Bills</small><strong>${s.count}</strong></div>
      <div class="stat-card"><small>Total Billed</small><strong>${money(s.total_billed)}</strong></div>
      <div class="stat-card"><small>Collected</small><strong style="color:var(--green)">${money(s.total_paid)}</strong></div>
      <div class="stat-card"><small>Balance Due</small><strong style="color:var(--red)">${money(s.total_due)}</strong></div>
    `;
    $("regBody").innerHTML = res.bills.length
      ? res.bills.map((b) => `
        <tr>
          <td class="mono"><strong>${esc(b.bill_number)}</strong>${b.revision_no > 1 ? ` <span class="badge badge-teal">R${b.revision_no}</span>` : ""}</td>
          <td>${esc(b.bill_date)}</td>
          <td>${esc(b.stockist_name)}</td>
          <td>${esc(b.party_name)}</td>
          <td class="num">${b.item_count}</td>
          <td class="num">${money(b.net_total)}</td>
          <td class="num">${money(b.amount_paid)} <span class="small muted">(${b.payment_count || 0})</span></td>
          <td class="num"><strong>${money(b.balance_due)}</strong></td>
          <td><span class="badge badge-${b.payment_status.toLowerCase()}">${esc(b.payment_status)}</span></td>
          <td style="white-space:nowrap">
            <button class="btn btn-sm" data-openbill="${b.bill_id}">View</button>
            <button class="btn btn-sm btn-whatsapp" data-wabill="${b.bill_id}">WA</button>
          </td>
        </tr>`).join("")
      : `<tr><td colspan="10"><div class="empty-state"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/></svg><h4>No Estimated Bills yet</h4><p>Create your first bill from the New Bill tab to track party installments.</p></div></td></tr>`;

    $("regBody").querySelectorAll("[data-openbill]").forEach((btn) =>
      btn.addEventListener("click", async () => openBillModal(await api(`/api/sales/${btn.dataset.openbill}`)))
    );
    $("regBody").querySelectorAll("[data-wabill]").forEach((btn) =>
      btn.addEventListener("click", async () => shareBillWhatsApp(await api(`/api/sales/${btn.dataset.wabill}`)))
    );
  }
  $("btnRegRefresh").addEventListener("click", loadRegister);
  $("btnRegCsv").addEventListener("click", () => (window.location = `/api/sales/export/csv?${regQuery()}`));

  // ---------- TAB 5: SETTINGS, TEAM & SYNC ----------
  $("btnSaveSettings").addEventListener("click", async () => {
    try {
      await api("/api/settings", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ business_name: $("setBizName").value, business_phone: $("setBizPhone").value, business_address: $("setBizAddr").value, payment_footer: $("setFooter").value }),
      });
      toast("Business details saved.");
      loadMeta();
    } catch (err) { toast(err.message, true); }
  });

  $("btnSignOut").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.reload();
  });

  async function loadSettingsAndHealth() {
    const [h, team] = await Promise.all([api("/api/health"), api("/api/team").catch(() => null)]);
    if (team) {
      $("teamRoleBadge").textContent = team.role || "OWNER";
      const memberRows = (team.members || []).map((m) => `<tr><td><strong>${esc(m.display_name)}</strong></td><td class="mono">${esc(m.username)}</td><td><span class="badge badge-${m.role === "OWNER" ? "teal" : "unknown"}">${esc(m.role)}</span></td></tr>`).join("");
      $("teamBox").innerHTML = `
        <div class="grid grid-3" style="margin-bottom:10px">
          <div class="stat-card"><small>Workspace</small><strong style="font-size:15px">${esc(team.workspace_name || team.tenant_id)}</strong><span class="stat-sub mono">${esc(team.tenant_id)}</span></div>
          <div class="stat-card"><small>Signed In As</small><strong style="font-size:15px">${esc(state.auth.user?.display_name || "Owner")}</strong><span class="stat-sub mono">${esc(state.auth.user?.username || "")}</span></div>
          ${team.invite_code ? `<div class="stat-card"><small>Staff Invite Code</small><strong class="mono" style="font-size:17px">${esc(team.invite_code)}</strong><div style="margin-top:4px;display:flex;gap:6px"><button class="btn btn-sm" id="btnCopyInvite">Copy</button><button class="btn btn-sm" id="btnRegenInvite">Regenerate</button></div></div>` : ""}
        </div>
        ${memberRows ? `<div class="tbl-wrap"><table><thead><tr><th>Name</th><th>Username</th><th>Role</th></tr></thead><tbody>${memberRows}</tbody></table></div>` : `<div class="small muted">Create an account with username &amp; password anytime to manage staff access.</div>`}
      `;
      $("btnCopyInvite")?.addEventListener("click", () => { navigator.clipboard?.writeText(team.invite_code); toast("Invite code copied!"); });
      $("btnRegenInvite")?.addEventListener("click", async () => {
        await api("/api/team/invite/regenerate", { method: "POST" });
        toast("Invite code regenerated.");
        loadSettingsAndHealth();
      });
    }

    const st = h.storage || {};
    renderSyncPill(st);
    $("syncStatusBox").innerHTML = `
      <div class="grid grid-4">
        <div class="stat-card"><small>Storage Mode</small><strong>${st.gdrive_connected ? "Google Drive" : "Local Cache"}</strong><span class="stat-sub">${esc(st.status || "")}</span></div>
        <div class="stat-card"><small>Pending Queue</small><strong>${st.pending_events || 0} ev / ${st.pending_files || 0} file(s)</strong><span class="stat-sub">Seq #${st.last_event_seq || 0}</span></div>
        <div class="stat-card"><small>Compacted Snapshot</small><strong>#${st.snapshot_event_seq || 0}</strong><span class="stat-sub">Synced total: ${st.total_events_synced || 0}</span></div>
        <div class="stat-card"><small>Last Sync</small><strong style="font-size:13px">${st.last_sync_at ? esc(st.last_sync_at.slice(0, 19).replace("T", " ")) : "Not yet"}</strong>${st.last_error ? `<span class="small" style="color:var(--red)">${esc(st.last_error)}</span>` : ""}</div>
      </div>`;

    const ai = h.ai || {};
    const rows = Object.entries(ai.usage_by_provider || {}).map(([prov, stats]) => `
      <tr><td><strong>${esc(prov)}</strong></td><td class="num">${stats.calls}</td><td class="num">${stats.ok_calls}</td><td class="num">${stats.error_calls}</td><td class="num">${stats.input_tokens || 0} / ${stats.output_tokens || 0}</td><td class="num">$${Number(stats.total_cost_usd || 0).toFixed(4)}</td></tr>`).join("");
    $("aiStatusBox").innerHTML = `
      <div class="grid grid-3" style="margin-bottom:10px">
        <div class="stat-card"><small>Gemini Primary</small><strong>${ai.gemini_configured ? "Configured" : "Missing Key"}</strong><span class="stat-sub">${esc((ai.gemini_models || []).join(" → "))}</span></div>
        <div class="stat-card"><small>OpenAI Fallback</small><strong style="color:${ai.openai_fallback_enabled ? "#b45309" : "#15803d"}">${ai.openai_fallback_enabled ? "ENABLED" : "OFF (Safe)"}</strong><span class="stat-sub">Hard cap: $${Number(ai.openai_lifetime_cap_usd || 0.8).toFixed(2)} lifetime</span></div>
        <div class="stat-card"><small>OpenAI Spent</small><strong>$${Number(ai.openai_spent_usd || 0).toFixed(4)}</strong><span class="stat-sub">Blocked before $1.00</span></div>
      </div>
      ${rows ? `<div class="tbl-wrap"><table><thead><tr><th>Provider</th><th class="num">Calls</th><th class="num">OK</th><th class="num">Err</th><th class="num">Tokens (In/Out)</th><th class="num">Est. Cost</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<div class="muted">No AI extractions run yet.</div>`}`;
  }

  function renderSyncPill(st) {
    const pill = $("syncPill");
    if (!pill || !st) return;
    const labels = { synced: "Drive Synced", syncing: "Syncing...", pending: `Syncing (${(st.pending_events || 0) + (st.pending_files || 0)})`, error: "Sync Error", local_only: "Local Cache" };
    pill.textContent = labels[st.status] || st.status || "Sync";
    pill.className = `sync-pill ${st.status || ""}`;
  }

  async function pollSyncStatus() {
    try { renderSyncPill(await api("/api/sync/status")); } catch { /* ignore */ }
  }

  async function triggerSyncNow() {
    const pill = $("syncPill");
    const orig = pill.textContent;
    pill.textContent = "Syncing...";
    try {
      const res = await api("/api/sync/now?compact=true", { method: "POST" });
      renderSyncPill(res.sync);
      toast(res.message || "Synced & compacted to Google Drive!");
      if ($("tab-settings").classList.contains("active")) loadSettingsAndHealth();
    } catch (err) { pill.textContent = orig; toast(err.message, true); }
  }
  $("syncPill").addEventListener("click", triggerSyncNow);
  $("btnSyncNowSettings").addEventListener("click", triggerSyncNow);

  // ---------- Multi-User Auth UI ----------
  document.querySelectorAll(".auth-tab").forEach((t) =>
    t.addEventListener("click", () => {
      document.querySelectorAll(".auth-tab").forEach((x) => x.classList.toggle("active", x === t));
      const mode = t.dataset.authMode;
      $("authLoginPane").style.display = mode === "login" ? "block" : "none";
      $("authRegisterPane").style.display = mode === "register" ? "block" : "none";
      $("lockErr").textContent = "";
    })
  );

  $("btnTogglePw")?.addEventListener("click", () => {
    const inp = $("loginPassword");
    inp.type = inp.type === "password" ? "text" : "password";
  });

  function shakeLock(msg) {
    $("lockErr").textContent = msg;
    const card = $("lockCard");
    if (card) { card.classList.remove("shake"); void card.offsetWidth; card.classList.add("shake"); }
  }

  $("btnLoginSubmit").addEventListener("click", async () => {
    $("lockErr").textContent = "";
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: $("loginUsername").value.trim(), password: $("loginPassword").value }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) return shakeLock(data.detail || "Sign in failed.");
      state.auth.user = data.user;
      $("lockOverlay").classList.remove("open");
      $("loginPassword").value = "";
      await bootData();
    } catch (err) { shakeLock(err.message); }
  });
  $("loginPassword").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnLoginSubmit").click(); });

  $("btnUnlock").addEventListener("click", async () => {
    $("lockErr").textContent = "";
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passcode: $("lockPasscode").value.trim() }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) return shakeLock(data.detail || "Wrong passcode.");
      state.auth.user = data.user;
      $("lockOverlay").classList.remove("open");
      $("lockPasscode").value = "";
      await bootData();
    } catch (err) { shakeLock(err.message); }
  });
  $("lockPasscode").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btnUnlock").click(); });

  $("btnRegisterSubmit").addEventListener("click", async () => {
    $("lockErr").textContent = "";
    try {
      const resp = await fetch("/api/auth/register", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_name: $("regName").value.trim(),
          business_name: $("regBizName").value.trim(),
          username: $("regUsername").value.trim(),
          password: $("regPassword").value,
          invite_code: $("regInvite").value.trim(),
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) return shakeLock(data.detail || "Registration failed.");
      state.auth.user = data.user;
      $("lockOverlay").classList.remove("open");
      toast("Workspace created! Welcome, " + (data.user?.display_name || ""));
      await bootData();
    } catch (err) { shakeLock(err.message); }
  });

  async function bootData() {
    await Promise.all([loadMeta(), loadIntakeHistory(), loadHomeKpis()]);
    if (!window.__syncPoller) window.__syncPoller = setInterval(pollSyncStatus, 30000);
  }

  (async function boot() {
    try {
      const auth = await fetch("/api/auth/status").then((r) => r.json());
      state.auth = auth;
      if (auth.google_oauth_enabled) {
        $("btnGoogleLogin").style.display = "inline-flex";
        $("googleOrDivider").style.display = "block";
      }
      if (auth.legacy_passcode_available) $("legacyPassWrap").style.display = "block";
      if (auth.allow_signup === false) $("authTabRegister").style.display = "none";
      const oauthErr = new URLSearchParams(window.location.search).get("auth_error");
      if (oauthErr) toast("Google sign-in error: " + oauthErr, true);
      if (auth.auth_required && !auth.authenticated) {
        $("lockOverlay").classList.add("open");
        return;
      }
      await bootData();
    } catch (err) {
      toast("Startup error: " + err.message, true);
    }
  })();
})();
