(() => {
  "use strict";

  const state = {
    auth: { user: null },
    minSeq: 0,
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
  const NEW_OPT = "__NEW__";
  const normName = (s) => String(s ?? "").trim().replace(/\s+/g, " ").toLowerCase();

  function populateCombo(sel, inp, names, currentVal, emptyLabel, newLabel) {
    const cleanCur = String(currentVal || "").trim();
    const curNorm = normName(cleanCur);
    const match = names.find((n) => normName(n) === curNorm && curNorm);
    sel.innerHTML =
      `<option value="">${esc(emptyLabel)}</option>` +
      names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("") +
      `<option value="${NEW_OPT}">${esc(newLabel)}</option>`;
    if (match) {
      sel.value = match;
      inp.style.display = "none";
      inp.value = "";
    } else if (cleanCur) {
      sel.value = NEW_OPT;
      inp.style.display = "block";
      inp.value = cleanCur;
    } else {
      sel.value = "";
      inp.style.display = "none";
      inp.value = "";
    }
  }

  function wireCombo(sel, inp, onChange = null) {
    sel.addEventListener("change", () => {
      if (sel.value === NEW_OPT) {
        inp.style.display = "block";
        inp.focus();
      } else {
        inp.style.display = "none";
        inp.value = "";
      }
      if (onChange) onChange(sel.value);
    });
  }

  function readCombo(sel, inp) {
    if (!sel) return "";
    if (sel.value === NEW_OPT) return (inp?.value || "").trim();
    return (sel.value || "").trim();
  }

  function populateProductCombo(sel, inp, currentVal, companyName = "") {
    const cleanCur = String(currentVal || "").trim();
    const curNorm = normName(cleanCur);
    const compNorm = normName(companyName);
    const prods = state.meta.products || [];
    const compMatch = compNorm ? (state.meta.companies || []).find((c) => normName(c.name) === compNorm) : null;
    const cid = compMatch ? Number(compMatch.company_id) : null;

    const mine = [];
    const others = [];
    prods.forEach((p) => {
      const belongs = (cid && Number(p.company_id) === cid) || (compNorm && normName(p.manufacturer) === compNorm);
      (belongs ? mine : others).push(p);
    });
    const optHtml = (arr) => arr.map((p) => `<option value="${esc(p.canonical_name)}">${esc(p.canonical_name)}</option>`).join("");
    let html = `<option value="">Select product...</option>`;
    if (mine.length) html += `<optgroup label="${esc(companyName || "Company")}">${optHtml(mine)}</optgroup>`;
    if (others.length) html += `<optgroup label="${mine.length ? "Other Products" : "Products"}">${optHtml(others)}</optgroup>`;
    html += `<option value="${NEW_OPT}">+ New product...</option>`;
    sel.innerHTML = html;

    const match = prods.find((p) => normName(p.canonical_name) === curNorm && curNorm);
    if (match) {
      sel.value = match.canonical_name;
      inp.style.display = "none";
      inp.value = "";
    } else if (cleanCur) {
      sel.value = NEW_OPT;
      inp.style.display = "block";
      inp.value = cleanCur;
    } else {
      sel.value = "";
      inp.style.display = "none";
      inp.value = "";
    }
  }

  function isImageMimeOrName(mime, name) {
    const m = String(mime || "").toLowerCase();
    const n = String(name || "").toLowerCase();
    return m.startsWith("image/") || /\.(jpg|jpeg|png|webp|gif|bmp|heic|heif)$/.test(n);
  }

  function renderAttachmentsHtml(items, urlFn) {
    if (!items || !items.length) return "";
    const parts = items.map((im) => {
      const url = urlFn(im);
      const name = im.original_filename || im.stored_rel_path || "file";
      if (isImageMimeOrName(im.content_type, im.stored_rel_path || name)) {
        return `<img src="${esc(url)}" alt="${esc(name)}" style="width:110px;height:110px;object-fit:cover;border-radius:10px;border:1px solid #cbd5e1;cursor:zoom-in" onclick="window.__lightbox(this.src)">`;
      }
      const isPdf = String(im.content_type || "").includes("pdf") || name.toLowerCase().endsWith(".pdf");
      return `<a class="file-chip" href="${esc(url)}" target="_blank" rel="noopener" style="text-decoration:none">${isPdf ? "PDF" : "TXT"}: <span>${esc(name)}</span></a>`;
    });
    return `<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px">${parts.join("")}</div>`;
  }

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

  let loaderCount = 0;
  let loaderTimer = null;
  function labelForRequest(url, method) {
    if (url.includes("/intake/extract")) return "Reading photos...";
    if (url.includes("/intake/commit")) return "Saving stock...";
    if (url.includes("/sync/now")) return "Syncing...";
    if (url.includes("/payments")) return "Updating payment...";
    if (url.includes("/void")) return "Voiding bill...";
    if (url.includes("/sales") && method === "POST") return "Creating bill...";
    if (url.includes("/sales") && method === "PUT") return "Saving bill...";
    if (url.includes("/pdf")) return "Preparing PDF...";
    if (url.includes("/lots/") && method === "PUT") return "Saving stock...";
    if (url.includes("/settings")) return "Saving settings...";
    if (url.includes("/snapshot")) return "Preparing snapshot...";
    if (url.includes("/analytics")) return "Loading analytics...";
    if (url.includes("/auth/logout")) return "Signing out...";
    return method === "GET" ? "Loading..." : "Saving...";
  }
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
  function flashLoader(text = "Preparing download...") {
    showLoader(text, false);
    setTimeout(hideLoader, 1100);
  }

  async function api(url, opts = {}) {
    const { silent = false, loadingText = "", ...fetchOpts } = opts;
    const method = (fetchOpts.method || "GET").toUpperCase();
    const isMut = method !== "GET" && method !== "HEAD";
    if (!silent) showLoader(loadingText || labelForRequest(url, method), isMut);
    const headers = new Headers(fetchOpts.headers || {});
    if (state.minSeq > 0) headers.set("X-Min-Seq", String(state.minSeq));
    try {
      const resp = await fetch(url, { ...fetchOpts, headers, cache: "no-store" });
      const seqHdr = Number(resp.headers.get("X-Store-Seq") || 0);
      if (seqHdr > state.minSeq) state.minSeq = seqHdr;
      if (resp.status === 401 && !url.startsWith("/api/auth/")) {
        $("lockOverlay").classList.add("open");
        throw new Error("Sign in required.");
      }
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try {
          detail = (await resp.json()).detail || detail;
        } catch {
          detail = await resp.text().catch(() => detail);
        }
        throw new Error(detail);
      }
      return await resp.json();
    } finally {
      if (!silent) hideLoader();
    }
  }

  function openModal(title, html) {
    $("modalTitle").textContent = title;
    $("modalBody").innerHTML = html;
    $("modalBackdrop").classList.add("open");
  }
  function closeModal() {
    $("modalBackdrop").classList.remove("open");
  }
  $("btnCloseModal").addEventListener("click", closeModal);
  $("modalBackdrop").addEventListener("click", (e) => { if (e.target === $("modalBackdrop")) closeModal(); });

  function showLightbox(url) {
    openModal("Photo", `<img class="lightbox-img" src="${esc(url)}" alt="Photo">`);
  }
  window.__lightbox = showLightbox;

  // Navigation
  function switchTab(tab) {
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    document.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (tab === "stock") loadInventory();
    if (tab === "newbill") prepareNewBillTab();
    if (tab === "register") loadRegister();
    if (tab === "analytics") loadAnalytics();
    if (tab === "settings") loadSettingsAndHealth();
    if (tab === "intake") { loadIntakeHistory(); loadHomeKpis(); }
  }
  document.querySelectorAll("[data-tab]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  document.querySelectorAll("[data-jump]").forEach((card) => card.addEventListener("click", () => switchTab(card.dataset.jump)));

  async function loadHomeKpis() {
    try {
      const h = await api("/api/health");
      if (h.needs_reauth) { $("lockOverlay").classList.add("open"); return; }
      const st = h.stats || {};
      if ($("kpiProducts")) $("kpiProducts").textContent = st.active_products ?? 0;
      if ($("kpiBills")) $("kpiBills").textContent = st.sales_count ?? 0;
      if ($("kpiBilled")) $("kpiBilled").textContent = money(st.total_billed || 0);
      if ($("kpiDue")) $("kpiDue").textContent = money(st.total_due || 0);
      if (h.storage) renderSyncPill(h.storage);
    } catch { /* ignore */ }
  }

  async function loadMeta() {
    state.meta = await api("/api/meta");
    const fillDl = (id, arr, key = "name") => {
      $(id).innerHTML = (arr || []).map((x) => `<option value="${esc(x[key])}">`).join("");
    };
    fillDl("dlCompanies", state.meta.companies);
    fillDl("dlStockists", state.meta.stockists);
    fillDl("dlParties", state.meta.parties);
    fillDl("dlProducts", state.meta.products, "canonical_name");

    const stockistOpts = (label) =>
      `<option value="">${label}</option>` +
      (state.meta.stockists || []).map((s) => `<option value="${s.stockist_id}">${esc(s.name)}</option>`).join("");

    const curStk = $("stockStockistFilter").value;
    $("stockStockistFilter").innerHTML = stockistOpts("All Stockists");
    $("stockStockistFilter").value = curStk;

    const curNbStk = $("nbStockist").value;
    $("nbStockist").innerHTML = stockistOpts("Select stockist...");
    $("nbStockist").value = curNbStk;

    const curRegStk = $("regStockist").value;
    $("regStockist").innerHTML = stockistOpts("All Stockists");
    $("regStockist").value = curRegStk;

    const curAnStk = $("anStockist").value;
    $("anStockist").innerHTML = stockistOpts("All Stockists");
    $("anStockist").value = curAnStk;

    const curRegPty = $("regParty").value;
    $("regParty").innerHTML =
      `<option value="">All Parties</option>` +
      (state.meta.parties || []).map((p) => `<option value="${p.party_id}">${esc(p.name)}</option>`).join("");
    $("regParty").value = curRegPty;

    const curNbParty = readCombo($("nbPartySel"), $("nbParty"));
    populateCombo(
      $("nbPartySel"), $("nbParty"),
      (state.meta.parties || []).map((p) => p.name),
      curNbParty, "Select party...", "+ New party..."
    );

    const s = state.meta.settings || {};
    $("setBizName").value = s.business_name || "";
    $("setBizPhone").value = s.business_phone || "";
    $("setBizAddr").value = s.business_address || "";
    $("setBizGstin").value = s.business_gstin || "";
    $("setBizDlNo").value = s.business_dl_no || "";
    $("setFooter").value = s.payment_footer || "";
    if ($("catCompaniesBox")) renderCatalog();

    // Keep open Intake dropdowns synced with latest Master Catalog
    const curRvComp = readCombo($("rvCompanySel"), $("rvCompany"));
    const curRvStk = readCombo($("rvStockistSel"), $("rvStockist"));
    if ($("rvCompanySel")) {
      populateCombo($("rvCompanySel"), $("rvCompany"), (state.meta.companies || []).map((c) => c.name), curRvComp, "Select company...", "+ New company...");
    }
    if ($("rvStockistSel")) {
      populateCombo($("rvStockistSel"), $("rvStockist"), (state.meta.stockists || []).map((s) => s.name), curRvStk, "Select stockist...", "+ New stockist...");
    }
    document.querySelectorAll("#reviewItemsList .item-card").forEach((card) => {
      const sel = card.querySelector(".r-name-sel");
      const inp = card.querySelector(".r-name");
      if (sel && inp) populateProductCombo(sel, inp, readCombo(sel, inp), curRvComp);
    });
  }

  // ---------- Intake ----------
  function refreshExtractButton() {
    const hasFiles = state.selectedFiles.length > 0;
    const hasText = ($("intakeText")?.value || "").trim().length > 0;
    $("btnExtractAI").disabled = !(hasFiles || hasText);
    $("btnClearPhotos").style.display = (hasFiles || hasText) ? "inline-flex" : "none";
  }

  function renderSelectedThumbs() {
    const box = $("selectedThumbs");
    box.innerHTML = "";
    state.selectedFiles.forEach((file, idx) => {
      if (isImageMimeOrName(file.type, file.name)) {
        const url = URL.createObjectURL(file);
        const div = document.createElement("div");
        div.className = "thumb-item";
        div.innerHTML = `<img src="${url}" alt="photo"><button type="button" title="Remove">&times;</button>`;
        div.querySelector("img").addEventListener("click", () => showLightbox(url));
        div.querySelector("button").addEventListener("click", () => {
          state.selectedFiles.splice(idx, 1);
          renderSelectedThumbs();
        });
        box.appendChild(div);
      } else {
        const isPdf = (file.type || "").includes("pdf") || file.name.toLowerCase().endsWith(".pdf");
        const chip = document.createElement("div");
        chip.className = "file-chip";
        chip.innerHTML = `<strong>${isPdf ? "PDF" : "TXT"}</strong><span>${esc(file.name)}</span><button type="button" title="Remove">&times;</button>`;
        chip.querySelector("button").addEventListener("click", () => {
          state.selectedFiles.splice(idx, 1);
          renderSelectedThumbs();
        });
        box.appendChild(chip);
      }
    });
    refreshExtractButton();
  }

  const dropZone = $("uploadDropZone");
  if (dropZone) {
    ["dragenter", "dragover"].forEach((ev) => dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.add("dragover"); }));
    ["dragleave", "drop"].forEach((ev) => dropZone.addEventListener(ev, (e) => { e.preventDefault(); dropZone.classList.remove("dragover"); }));
    dropZone.addEventListener("drop", (e) => { if (e.dataTransfer?.files) addFiles(e.dataTransfer.files); });
  }

  function addFiles(fileList) {
    for (const f of fileList) {
      const ok =
        isImageMimeOrName(f.type, f.name) ||
        f.type === "application/pdf" || /\.pdf$/i.test(f.name) ||
        f.type.startsWith("text/") || /\.(txt|csv|tsv|log)$/i.test(f.name);
      if (ok) state.selectedFiles.push(f);
      else toast(`Unsupported file: ${f.name}`, true);
    }
    renderSelectedThumbs();
  }
  $("cameraInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("galleryInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("intakeText").addEventListener("input", refreshExtractButton);
  $("btnClearPhotos").addEventListener("click", () => {
    state.selectedFiles = [];
    $("intakeText").value = "";
    renderSelectedThumbs();
    $("extractStatus").textContent = "";
  });

  function compressImage(file, maxDim = 1600, quality = 0.84) {
    if (!isImageMimeOrName(file.type, file.name)) return Promise.resolve(file);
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
    const rawText = $("intakeText").value.trim();
    if (!state.selectedFiles.length && !rawText) return;
    const btn = $("btnExtractAI");
    btn.disabled = true;
    const orig = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span> Extracting...`;
    $("extractStatus").textContent = "Processing inputs...";
    try {
      const fd = new FormData();
      const prepared = await Promise.all(state.selectedFiles.map((f) => compressImage(f)));
      prepared.forEach((f) => fd.append("files", f));
      if (rawText) fd.append("text", rawText);
      const res = await api("/api/intake/extract", { method: "POST", body: fd });
      state.stagedImages = res.staged_images || [];
      state.reviewMode = "AI";
      openReviewForm(res.extracted, res.staged_images, res.duplicates || []);
      $("extractStatus").textContent = `Done (${res.extracted.ai_model}). Review below.`;
      toast("Ready to review");
    } catch (err) {
      $("extractStatus").textContent = "Error: " + err.message;
      toast(err.message, true);
    } finally {
      refreshExtractButton();
      btn.innerHTML = orig;
    }
  });

  function setUploadOpen(open, shouldScroll = false) {
    const dz = $("uploadDropZone");
    const btn = $("btnToggleUpload");
    if (!dz || !btn) return;
    dz.style.display = open ? "block" : "none";
    btn.textContent = open ? "Hide Upload Bills" : "Upload Bills / Photos / PDF";
    if (open && shouldScroll) dz.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  $("btnToggleUpload")?.addEventListener("click", () => {
    const open = $("uploadDropZone").style.display === "none";
    setUploadOpen(open, open);
  });

  function openBlankManualForm(shouldScroll = false) {
    state.stagedImages = [];
    state.reviewMode = "MANUAL";
    openReviewForm({
      company_name: "", stockist_name: "", bill_no: "", bill_date: todayISO(), document_type: "manual",
      grand_total: 0, notes: "", extra_fields: {}, review_flags: [],
      items: [{ product_name: "", batch_no: "", expiry_date: "", qty: 1, free_qty: 0, purchase_rate: 0, mrp: 0, sale_rate: 0, discount_pct: 0, gst_pct: 0, line_total: 0, confidence: "high", warnings: [], extra_fields: {} }],
    }, [], [], shouldScroll);
  }
  $("btnStartManual").addEventListener("click", () => openBlankManualForm(true));

  wireCombo($("rvCompanySel"), $("rvCompany"), () => {
    const comp = readCombo($("rvCompanySel"), $("rvCompany"));
    document.querySelectorAll("#reviewItemsList .item-card").forEach((card) => {
      const sel = card.querySelector(".r-name-sel");
      const inp = card.querySelector(".r-name");
      populateProductCombo(sel, inp, readCombo(sel, inp), comp);
    });
  });
  wireCombo($("rvStockistSel"), $("rvStockist"));
  wireCombo($("nbPartySel"), $("nbParty"), (val) => {
    if (!val || val === NEW_OPT) return;
    const match = (state.meta.parties || []).find((p) => normName(p.name) === normName(val));
    if (match) {
      $("nbClinic").value = match.clinic_name || "";
      $("nbPhone").value = match.phone || "";
    }
  });

  function openReviewForm(data, stagedImages, duplicates, shouldScroll = true) {
    state.reviewMeta = {
      ai_provider: data.ai_provider || "", ai_model: data.ai_model || "",
      raw_ai_json: data.raw_ai_json || "", extra_fields: data.extra_fields || {},
    };
    if ($("reviewTitle")) $("reviewTitle").textContent = state.reviewMode === "AI" ? "Review Entry" : "Add Manually";
    $("reviewModeBadge").textContent = state.reviewMode === "AI" ? (data.ai_model || "AI") : "MANUAL";
    $("reviewModeBadge").className = `badge ${state.reviewMode === "AI" ? "badge-ai" : "badge-manual"}`;

    const imgCol = $("reviewImagesCol");
    if (stagedImages.length > 0) {
      $("reviewLayout").classList.add("split-review");
      imgCol.style.display = "block";
      imgCol.innerHTML = renderAttachmentsHtml(stagedImages, (im) => im.preview_url);
    } else {
      $("reviewLayout").classList.remove("split-review");
      imgCol.style.display = "none";
      imgCol.innerHTML = "";
    }

    const alerts = [];
    if (duplicates.length > 0) {
      alerts.push(`<div class="banner banner-warn">Duplicate warning: Bill <b>${esc(duplicates[0].bill_no)}</b> from <b>${esc(duplicates[0].company_name)}</b> already exists (Doc #${duplicates[0].doc_id}).</div>`);
    }
    (data.review_flags || []).forEach((flag) => alerts.push(`<div class="banner banner-warn">${esc(flag)}</div>`));
    $("reviewAlerts").innerHTML = alerts.join("");

    populateCombo($("rvCompanySel"), $("rvCompany"), (state.meta.companies || []).map((c) => c.name), data.company_name || "", "Select company...", "+ New company...");
    populateCombo($("rvStockistSel"), $("rvStockist"), (state.meta.stockists || []).map((s) => s.name), data.stockist_name || "", "Select stockist...", "+ New stockist...");
    $("rvBillNo").value = data.bill_no || "";
    $("rvBillDate").value = data.bill_date || todayISO();
    $("rvDocType").value = data.document_type || (state.reviewMode === "MANUAL" ? "manual" : "mixed");
    $("rvGrandTotal").value = Number(data.grand_total || 0) > 0 ? data.grand_total : "";
    $("rvNotes").value = data.notes || "";

    const extraEntries = Object.entries(data.extra_fields || {});
    $("rvExtraFields").innerHTML = extraEntries.map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("");

    const list = $("reviewItemsList");
    list.innerHTML = "";
    (data.items && data.items.length ? data.items : [{}]).forEach((item) => addReviewItemCard(item));

    $("reviewCard").style.display = "block";
    if (shouldScroll) $("reviewCard").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renumberCards(containerSelector) {
    document.querySelectorAll(`${containerSelector} .item-card-num`).forEach((el, i) => {
      el.textContent = `Item ${i + 1}`;
    });
  }

  function addReviewItemCard(item = {}) {
    const list = $("reviewItemsList");
    const card = document.createElement("div");
    card.className = "item-card";
    const conf = (item.confidence || "high").toLowerCase();
    const warns = (item.warnings || []).join(" | ");
    card.dataset.extra = JSON.stringify(item.extra_fields || {});
    card.dataset.hsn = item.hsn_code || "";
    card.dataset.pack = item.pack_size || "";
    card.dataset.mfg = item.manufacturer || "";
    card.innerHTML = `
      <div class="item-card-head">
        <div class="toolbar-group">
          <strong class="item-card-num">Item</strong>
          <span class="badge badge-${conf}">${esc(conf)}</span>
        </div>
        <button type="button" class="btn btn-sm btn-danger r-del">Remove</button>
      </div>
      ${warns ? `<div class="small" style="color:var(--amber);margin-bottom:8px">${esc(warns)}</div>` : ""}
      <div class="item-card-grid">
        <label class="field span-full">Product *
          <select class="r-name-sel"></select>
          <input class="r-name combo-input" placeholder="New product name" style="display:none">
        </label>
        <label class="field">Batch
          <input class="r-batch" value="${esc(item.batch_no || "")}" placeholder="Batch">
        </label>
        <label class="field">Expiry
          <input class="r-exp" value="${esc(item.expiry_date || "")}" placeholder="MM/YYYY">
        </label>
        <label class="field">Qty *
          <input class="r-qty" type="number" step="0.01" min="0" value="${esc(item.qty ?? 1)}">
        </label>
        <label class="field">Free
          <input class="r-free" type="number" step="0.01" min="0" value="${esc(item.free_qty ?? 0)}">
        </label>
        <label class="field">Buy Rate
          <input class="r-buy" type="number" step="0.01" min="0" value="${esc(item.purchase_rate ?? 0)}">
        </label>
        <label class="field">MRP
          <input class="r-mrp" type="number" step="0.01" min="0" value="${esc(item.mrp ?? 0)}">
        </label>
        <label class="field">PTR
          <input class="r-sale" type="number" step="0.01" min="0" value="${esc(item.sale_rate ?? (item.mrp || item.purchase_rate || 0))}">
        </label>
        <label class="field">Disc %
          <input class="r-disc" type="number" step="0.01" min="0" max="100" value="${esc(item.discount_pct ?? 0)}">
        </label>
        <label class="field">GST %
          <input class="r-gst" type="number" step="0.01" min="0" max="100" value="${esc(item.gst_pct ?? 0)}">
        </label>
        <label class="field">Line Total
          <input class="r-tot" type="number" step="0.01" min="0" value="${esc(item.line_total ?? 0)}">
        </label>
      </div>
    `;
    const prodSel = card.querySelector(".r-name-sel");
    const prodInp = card.querySelector(".r-name");
    populateProductCombo(prodSel, prodInp, item.product_name || "", readCombo($("rvCompanySel"), $("rvCompany")));
    wireCombo(prodSel, prodInp, (val) => {
      if (!val || val === NEW_OPT) return;
      const pm = (state.meta.products || []).find((p) => normName(p.canonical_name) === normName(val));
      if (pm) {
        if (!card.dataset.hsn) card.dataset.hsn = pm.hsn_code || "";
        if (!card.dataset.pack) card.dataset.pack = pm.pack_size || "";
        if (!card.dataset.mfg) card.dataset.mfg = pm.manufacturer || "";
      }
    });

    const recalc = () => {
      const q = Number(card.querySelector(".r-qty").value || 0);
      const r = Number(card.querySelector(".r-buy").value || 0);
      const d = Number(card.querySelector(".r-disc").value || 0);
      const g = Number(card.querySelector(".r-gst").value || 0);
      if (q > 0 && r > 0) card.querySelector(".r-tot").value = (q * r * (1 - d / 100) * (1 + g / 100)).toFixed(2);
    };
    [".r-qty", ".r-buy", ".r-disc", ".r-gst"].forEach((sel) => card.querySelector(sel).addEventListener("input", recalc));
    card.querySelector(".r-del").addEventListener("click", () => { card.remove(); renumberCards("#reviewItemsList"); });
    list.appendChild(card);
    renumberCards("#reviewItemsList");
  }
  $("btnAddReviewRow").addEventListener("click", () => addReviewItemCard({ qty: 1 }));

  $("btnCommitIntake").addEventListener("click", async () => {
    const stockist = readCombo($("rvStockistSel"), $("rvStockist"));
    if (!stockist) return toast("Select or enter a stockist.", true);
    const company = readCombo($("rvCompanySel"), $("rvCompany"));
    const items = [];
    document.querySelectorAll("#reviewItemsList .item-card").forEach((card) => {
      const name = readCombo(card.querySelector(".r-name-sel"), card.querySelector(".r-name"));
      if (!name) return;
      items.push({
        product_name: name, manufacturer: card.dataset.mfg || company || "", hsn_code: card.dataset.hsn || "", pack_size: card.dataset.pack || "",
        batch_no: card.querySelector(".r-batch").value.trim(),
        expiry_date: card.querySelector(".r-exp").value.trim(),
        qty: Number(card.querySelector(".r-qty").value || 0),
        free_qty: Number(card.querySelector(".r-free").value || 0),
        purchase_rate: Number(card.querySelector(".r-buy").value || 0),
        mrp: Number(card.querySelector(".r-mrp").value || 0),
        sale_rate: Number(card.querySelector(".r-sale").value || 0),
        discount_pct: Number(card.querySelector(".r-disc").value || 0),
        gst_pct: Number(card.querySelector(".r-gst").value || 0),
        line_total: Number(card.querySelector(".r-tot").value || 0),
        extra_fields: JSON.parse(card.dataset.extra || "{}"),
      });
    });
    if (!items.length) return toast("Add at least one item.", true);

    const btn = $("btnCommitIntake");
    btn.disabled = true;
    try {
      const res = await api("/api/intake/commit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          company_name: company,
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
      toast(`Saved Doc #${res.doc_id}`);
      state.selectedFiles = [];
      state.stagedImages = [];
      $("intakeText").value = "";
      renderSelectedThumbs();
      $("extractStatus").textContent = "";
      setUploadOpen(false);
      await Promise.all([loadMeta(), loadIntakeHistory(), loadHomeKpis()]);
      openBlankManualForm(false);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  async function loadIntakeHistory() {
    const docs = await api("/api/intake/documents");
    $("intakeHistoryList").innerHTML = docs.length
      ? docs.map((d) => `
        <div class="record-card">
          <div class="record-card-top">
            <div>
              <div class="record-card-title">${esc(d.company_name || "—")} &rarr; ${esc(d.stockist_name)}</div>
              <div class="small muted mono">#${d.doc_id} &bull; ${esc(d.bill_no || "No bill #")}</div>
            </div>
            <span class="badge badge-${d.entry_mode.toLowerCase()}">${esc(d.entry_mode)}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Date</small><span>${esc(d.bill_date || "-")}</span></div>
            <div class="rc-kv"><small>Items</small><span>${d.item_count}</span></div>
            <div class="rc-kv"><small>Photos</small><span>${d.image_count}</span></div>
            <div class="rc-kv"><small>Total</small><strong>${money(d.grand_total)}</strong></div>
          </div>
          <div class="record-card-actions">
            <button class="btn btn-sm" data-doc="${d.doc_id}">View</button>
          </div>
        </div>`).join("")
      : `<div class="empty-state"><h4>No intake yet</h4><p>Upload a bill photo or add manually.</p></div>`;

    $("intakeHistoryList").querySelectorAll("[data-doc]").forEach((btn) =>
      btn.addEventListener("click", () => openDocModal(btn.dataset.doc))
    );
  }
  $("btnRefreshDocs").addEventListener("click", loadIntakeHistory);

  async function openDocModal(docId) {
    const d = await api(`/api/intake/documents/${docId}`);
    const extraChips = Object.entries(d.extra_fields || {}).map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("");
    const imgs = renderAttachmentsHtml(d.images || [], (im) => `/api/uploads/${im.stored_rel_path}`);
    const rows = (d.items || []).map((it) => `<tr>
      <td data-label="Product">${esc(it.product_name_raw)}</td>
      <td data-label="Batch" class="mono">${esc(it.batch_no || "-")}</td>
      <td data-label="Expiry">${esc(it.expiry_norm || it.expiry_raw || "-")}</td>
      <td data-label="Qty" class="num">${fmtQty(it.qty)} (+${fmtQty(it.free_qty)})</td>
      <td data-label="Buy Rate" class="num">${money(it.purchase_rate)}</td>
      <td data-label="MRP" class="num">${money(it.mrp)}</td>
      <td data-label="Total" class="num">${money(it.line_total)}</td>
    </tr>`).join("");
    openModal(`Doc #${d.doc_id} — ${d.bill_no || d.document_type}`, `
      <div class="grid grid-3" style="margin-bottom:10px">
        <div class="rc-kv"><small>Company</small><strong>${esc(d.company_name || "-")}</strong></div>
        <div class="rc-kv"><small>Stockist</small><strong>${esc(d.stockist_name)}</strong></div>
        <div class="rc-kv"><small>Date</small><span>${esc(d.bill_date || "-")}</span></div>
      </div>
      ${extraChips ? `<div class="kv-list" style="margin-bottom:10px">${extraChips}</div>` : ""}
      ${imgs}
      <table class="m-tbl">
        <thead><tr><th>Product</th><th>Batch</th><th>Expiry</th><th class="num">Qty</th><th class="num">Buy</th><th class="num">MRP</th><th class="num">Total</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    `);
  }

  // ---------- Stock ----------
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

    const sellableUnits = groups.reduce((s, g) => s + Number(g.sellable_qty ?? g.total_available_qty ?? 0), 0);
    const sellableVal = groups.reduce((s, g) => s + Number(g.sellable_stock_value ?? g.total_stock_value ?? 0), 0);
    const expiredVal = groups.reduce((s, g) => s + Number(g.expired_stock_value || 0), 0);
    $("stockStats").innerHTML = `
      <div class="stat-card"><small>Products</small><strong>${groups.length}</strong></div>
      <div class="stat-card"><small>Sellable Units</small><strong>${fmtQty(sellableUnits)}</strong></div>
      <div class="stat-card"><small>Sellable Value</small><strong>${money(sellableVal)}</strong></div>
      <div class="stat-card"><small>Expired Value</small><strong style="color:${expiredVal > 0 ? "var(--red)" : "var(--text)"}">${money(expiredVal)}</strong></div>
    `;

    const list = $("inventoryList");
    if (!groups.length) {
      list.innerHTML = `<div class="empty-state">
        <h4>No stock found</h4>
        <p>Add stock in Intake or clear filters.</p>
        <button class="btn btn-primary btn-sm" id="btnGoIntakeEmpty">Go to Intake</button>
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
              ${(g.manufacturer || g.pack_size || g.hsn_code) ? `<span class="muted">${esc([g.manufacturer, g.pack_size, g.hsn_code ? "HSN " + g.hsn_code : ""].filter(Boolean).join(" • "))}</span>` : ""}
            </div>
          </div>
          <div class="toolbar-group">
            ${hasExpired ? `<span class="badge badge-expired">Expired</span>` : (hasNear ? `<span class="badge badge-near_expiry">Near Exp</span>` : "")}
            <span class="badge badge-unknown">${g.variant_count} lot${g.variant_count === 1 ? "" : "s"}</span>
            <span class="badge badge-teal">Qty: ${fmtQty(g.total_available_qty)}</span>
          </div>
        </div>
        <div class="product-group-body">
          ${g.lots.map((l) => `
            <div class="lot-card">
              <div class="record-card-meta">
                <div class="rc-kv"><small>Stockist</small><span>${esc(l.stockist_name)}</span></div>
                <div class="rc-kv"><small>Batch</small><span class="mono"><strong>${esc(l.batch_no || "-")}</strong></span></div>
                <div class="rc-kv"><small>Expiry</small><span>${esc(l.expiry_norm || l.expiry_raw || "-")} <span class="badge badge-${l.expiry_status.toLowerCase()}">${esc(l.expiry_status.replace("_", " "))}</span>${l.is_disposed ? ` <span class="badge badge-void">WRITTEN OFF</span>` : ""}</span></div>
                <div class="rc-kv"><small>Available</small><strong>${fmtQty(l.available_qty)}</strong></div>
                <div class="rc-kv"><small>Buy Rate</small><span>${money(l.purchase_rate)}</span></div>
                <div class="rc-kv"><small>MRP</small><span>${money(l.mrp)}</span></div>
                <div class="rc-kv"><small>PTR</small><span>${money(l.sale_rate)}</span></div>
                <div class="rc-kv"><small>Origin</small><span class="small muted">${esc(l.company_name || "-")} / ${esc(l.source_bill_no || "Doc#" + l.source_doc_id)}</span></div>
              </div>
              <div class="record-card-actions">
                <button class="btn btn-sm btn-soft" data-trace="${l.lot_id}">Trace</button>
                <button class="btn btn-sm" data-editlot="${l.lot_id}">Edit</button>
                ${l.expiry_status === "EXPIRED" && l.available_qty > 0 ? `<button class="btn btn-sm btn-danger" data-wolot="${l.lot_id}">Write Off</button>` : ""}
              </div>
            </div>`).join("")}
        </div>
      </div>`;
    }).join("");

    list.querySelectorAll(".product-group-head").forEach((head) =>
      head.addEventListener("click", () => head.parentElement.classList.toggle("collapsed"))
    );
    list.querySelectorAll("[data-trace]").forEach((b) => b.addEventListener("click", () => openTraceModal(b.dataset.trace)));
    list.querySelectorAll("[data-editlot]").forEach((b) =>
      b.addEventListener("click", () => {
        const lid = Number(b.dataset.editlot);
        for (const g of state.inventoryGroups) {
          const lot = g.lots.find((x) => Number(x.lot_id) === lid);
          if (lot) { openEditLotModal(lot, g.canonical_name); break; }
        }
      })
    );
    list.querySelectorAll("[data-wolot]").forEach((b) =>
      b.addEventListener("click", () => {
        const lid = Number(b.dataset.wolot);
        for (const g of state.inventoryGroups) {
          const lot = g.lots.find((x) => Number(x.lot_id) === lid);
          if (lot) { openEditLotModal(lot, g.canonical_name, true); break; }
        }
      })
    );
  }

  async function openTraceModal(lotId) {
    const t = await api(`/api/lots/${lotId}/trace`);
    const { lot, origin_document: doc, forward_sales: sales, movements } = t;
    const imgs = renderAttachmentsHtml(doc.images || [], (im) => `/api/uploads/${im.stored_rel_path}`);
    const extras = Object.entries({ ...(doc.extra_fields || {}), ...(lot.extra_fields || {}) })
      .map(([k, v]) => `<span class="kv-chip"><b>${esc(k)}:</b> ${esc(v)}</span>`).join("");

    openModal(`Lot #${lot.lot_id} — ${lot.product_name}`, `
      <div class="banner banner-info">
        Batch: ${esc(lot.batch_no || "-")} &bull; Exp: ${esc(lot.expiry_norm || lot.expiry_raw || "-")} &bull; Buy: ${money(lot.purchase_rate)} &bull; MRP: ${money(lot.mrp)} &bull; Avail: ${fmtQty(lot.available_qty)} / ${fmtQty(lot.initial_qty + lot.free_qty)}
      </div>
      <h3>Origin</h3>
      <div class="grid grid-3" style="margin-bottom:8px">
        <div class="rc-kv"><small>Company</small><strong>${esc(doc.company_name || "-")}</strong></div>
        <div class="rc-kv"><small>Stockist</small><strong>${esc(doc.stockist_name)}</strong></div>
        <div class="rc-kv"><small>Bill / Date</small><span>${esc(doc.bill_no || "Doc#" + doc.doc_id)} (${esc(doc.bill_date || "-")})</span></div>
        <div class="rc-kv"><small>Entry</small><span>${esc(doc.entry_mode)} ${esc(doc.ai_model || "")}</span></div>
        <div class="rc-kv"><small>Type</small><span>${esc(doc.document_type)}</span></div>
        <div class="rc-kv"><small>Total</small><span>${money(doc.grand_total)}</span></div>
      </div>
      ${extras ? `<div class="kv-list" style="margin-bottom:10px">${extras}</div>` : ""}
      ${imgs ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">${imgs}</div>` : ""}

      <h3>Sales</h3>
      ${sales.length ? `<table class="m-tbl">
        <thead><tr><th>Bill</th><th>Date</th><th>Party</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th>Status</th></tr></thead>
        <tbody>${sales.map((s) => `<tr>
          <td data-label="Bill" class="mono">${esc(s.bill_number)}</td>
          <td data-label="Date">${esc(s.bill_date)}</td>
          <td data-label="Party">${esc(s.party_name)}</td>
          <td data-label="Qty" class="num">${fmtQty(s.qty)}</td>
          <td data-label="Bonus%" class="num">${s.bonus_pct || 0}%</td>
          <td data-label="MRP" class="num">${money(s.mrp_snapshot)}</td>
          <td data-label="PTR" class="num">${money(s.ptr)}</td>
          <td data-label="Status"><span class="badge badge-${s.payment_status.toLowerCase()}">${esc(s.payment_status)}</span></td>
        </tr>`).join("")}</tbody>
      </table>` : `<div class="muted">Not sold yet.</div>`}

      <h3 style="margin-top:14px">Movements</h3>
      <table class="m-tbl">
        <thead><tr><th>Time</th><th>Type</th><th class="num">Qty</th><th>Reason</th></tr></thead>
        <tbody>${movements.map((m) => `<tr>
          <td data-label="Time" class="small">${esc(m.created_at.slice(0, 16).replace("T", " "))}</td>
          <td data-label="Type">${esc(m.movement_type)}</td>
          <td data-label="Qty" class="num"><strong>${m.qty_delta > 0 ? "+" : ""}${fmtQty(m.qty_delta)}</strong></td>
          <td data-label="Reason">${esc(m.reason)}</td>
        </tr>`).join("")}</tbody>
      </table>
      ${(lot.modification_log || []).length ? `<div class="sec-block"><h3><span>Edit Log</span></h3>${lot.modification_log.slice().reverse().map((m) => `<div class="mod-log-item"><div><strong>${esc((m.edited_at || "").slice(0, 16).replace("T", " "))}</strong> &bull; ${esc(m.edited_by || "Owner")}</div>${m.reason ? `<div class="muted">${esc(m.reason)}</div>` : ""}<ul>${(m.changes || []).map((c) => `<li>${esc(c)}</li>`).join("")}</ul></div>`).join("")}</div>` : ""}
    `);
  }

  function openEditLotModal(lot, productName, focusWriteOff = false) {
    const defaultReason = lot.expiry_status === "EXPIRED" ? "EXPIRED" : "DAMAGED";
    const woSection = lot.available_qty > 0 ? `
      <div class="sec-block" id="woSection">
        <h3><span>Remove / Write Off Stock</span><span class="badge badge-void">No Hard Delete</span></h3>
        <div class="banner banner-warn">
          Batch <strong class="mono">${esc(lot.batch_no || "-")}</strong> &bull; Exp <strong>${esc(lot.expiry_norm || "-")}</strong> &bull; ${esc(lot.stockist_name)} &bull; Avail: <strong>${fmtQty(lot.available_qty)}</strong> &bull; Loss: <strong id="woLossVal">${money(lot.available_qty * lot.purchase_rate)}</strong>
        </div>
        <div class="grid grid-2">
          <label class="field">Reason Category *
            <select id="woCode">
              <option value="EXPIRED" ${defaultReason === "EXPIRED" ? "selected" : ""}>Expired</option>
              <option value="DAMAGED" ${defaultReason === "DAMAGED" ? "selected" : ""}>Damaged</option>
              <option value="RETURNED_TO_SUPPLIER">Returned to Supplier</option>
              <option value="WRONG_ENTRY">Wrong Entry</option>
              <option value="THEFT_LOSS">Lost / Missing</option>
              <option value="SAMPLE">Sample</option>
              <option value="OTHER">Other</option>
            </select>
          </label>
          <label class="field">Qty to Remove *
            <input id="woQty" type="number" step="0.01" min="0.01" max="${esc(lot.available_qty)}" value="${esc(lot.available_qty)}">
          </label>
          <label class="field span-full">Reason Note *
            <input id="woReason" placeholder="Why is this batch being removed?">
          </label>
        </div>
        <div style="display:flex;justify-content:flex-end;margin-top:10px">
          <button class="btn btn-danger btn-sm" id="btnDoWriteOff">Write Off Stock</button>
        </div>
      </div>` : `<div class="sec-block"><div class="small muted">Available qty is 0. Historical record is kept for audit and traceability.</div></div>`;

    openModal(`Edit Stock — ${productName}`, `
      <div class="grid grid-2">
        <label class="field span-full">Product *
          <select id="elProdSel"></select>
          <input id="elProd" class="combo-input" placeholder="New product name" style="display:none">
        </label>
        <label class="field">Stockist *
          <select id="elStkSel"></select>
          <input id="elStk" class="combo-input" placeholder="New stockist name" style="display:none">
        </label>
        <label class="field">Company
          <select id="elCompSel"></select>
          <input id="elComp" class="combo-input" placeholder="New company name" style="display:none">
        </label>
        <label class="field">Batch<input id="elBatch" value="${esc(lot.batch_no || "")}"></label>
        <label class="field">Expiry<input id="elExp" value="${esc(lot.expiry_norm || lot.expiry_raw || "")}" placeholder="MM/YYYY"></label>
        <label class="field">Available Qty<input id="elQty" type="number" step="0.01" min="0" value="${esc(lot.available_qty)}"></label>
        <label class="field">Buy Rate<input id="elBuy" type="number" step="0.01" min="0" value="${esc(lot.purchase_rate)}"></label>
        <label class="field">MRP<input id="elMrp" type="number" step="0.01" min="0" value="${esc(lot.mrp)}"></label>
        <label class="field">PTR<input id="elPtr" type="number" step="0.01" min="0" value="${esc(lot.sale_rate)}"></label>
        <label class="field">Disc %<input id="elDisc" type="number" step="0.01" min="0" max="100" value="${esc(lot.discount_pct)}"></label>
        <label class="field">GST %<input id="elGst" type="number" step="0.01" min="0" max="100" value="${esc(lot.gst_pct)}"></label>
        <label class="field">HSN<input id="elHsn" value="${esc(lot.hsn_code || "")}"></label>
        <label class="field">Pack<input id="elPack" value="${esc(lot.pack_size || "")}"></label>
        <label class="field">Rack / Shelf<input id="elRack" value="${esc(lot.rack_location || "")}" placeholder="e.g. A-2"></label>
        <label class="field">Mfg Date<input id="elMfg" value="${esc(lot.mfg_date || "")}" placeholder="MM/YYYY"></label>
        <label class="field span-full">Note<input id="elReason" placeholder="Optional"></label>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px;flex-wrap:wrap">
        <button class="btn" id="btnElCancel">Cancel</button>
        <button class="btn btn-primary" id="btnElSave">Save</button>
      </div>
      ${woSection}
    `);
    populateCombo($("elStkSel"), $("elStk"), (state.meta.stockists || []).map((s) => s.name), lot.stockist_name || "", "Select stockist...", "+ New stockist...");
    populateCombo($("elCompSel"), $("elComp"), (state.meta.companies || []).map((c) => c.name), lot.company_name || "", "Select company...", "+ New company...");
    populateProductCombo($("elProdSel"), $("elProd"), productName, lot.company_name || "");
    wireCombo($("elStkSel"), $("elStk"));
    wireCombo($("elCompSel"), $("elComp"), () => populateProductCombo($("elProdSel"), $("elProd"), readCombo($("elProdSel"), $("elProd")), readCombo($("elCompSel"), $("elComp"))));
    wireCombo($("elProdSel"), $("elProd"));

    $("woQty")?.addEventListener("input", () => {
      const q = Math.max(Number($("woQty").value || 0), 0);
      $("woLossVal").textContent = money(q * Number(lot.purchase_rate || 0));
    });
    $("btnDoWriteOff")?.addEventListener("click", async () => {
      const reason = $("woReason").value.trim();
      const qty = Number($("woQty").value || 0);
      const code = $("woCode").value;
      if (!reason) return toast("Enter a reason note.", true);
      if (qty <= 0 || qty > lot.available_qty) return toast("Enter valid qty to remove.", true);
      const loss = money(qty * Number(lot.purchase_rate || 0));
      if (!confirm(`Write off ${fmtQty(qty)} unit(s) of ${productName} (${code}, loss ${loss})?\n\nThis logs an audit entry and keeps bill history intact.`)) return;
      try {
        await api(`/api/lots/${lot.lot_id}/write-off`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ qty, reason_code: code, reason }),
        });
        toast("Stock written off");
        closeModal();
        await Promise.all([loadMeta(), loadInventory(), loadHomeKpis()]);
        if ($("tab-analytics").classList.contains("active")) loadAnalytics();
      } catch (err) { toast(err.message, true); }
    });
    if (focusWriteOff && $("woSection")) {
      setTimeout(() => $("woSection").scrollIntoView({ behavior: "smooth", block: "center" }), 60);
    }

    $("btnElCancel").addEventListener("click", closeModal);
    $("btnElSave").addEventListener("click", async () => {
      const btn = $("btnElSave");
      btn.disabled = true;
      try {
        const res = await api(`/api/lots/${lot.lot_id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            product_name: readCombo($("elProdSel"), $("elProd")),
            stockist_name: readCombo($("elStkSel"), $("elStk")),
            company_name: readCombo($("elCompSel"), $("elComp")),
            batch_no: $("elBatch").value.trim(),
            expiry_date: $("elExp").value.trim(),
            available_qty: Number($("elQty").value),
            purchase_rate: Number($("elBuy").value || 0),
            mrp: Number($("elMrp").value || 0),
            sale_rate: Number($("elPtr").value || 0),
            discount_pct: Number($("elDisc").value || 0),
            gst_pct: Number($("elGst").value || 0),
            hsn_code: $("elHsn").value.trim(),
            pack_size: $("elPack").value.trim(),
            rack_location: $("elRack").value.trim(),
            mfg_date: $("elMfg").value.trim(),
            reason: $("elReason").value.trim(),
          }),
        });
        toast(res.changes?.length ? "Stock updated" : "No changes");
        closeModal();
        await Promise.all([loadMeta(), loadInventory(), loadHomeKpis()]);
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
    });
  }

  function snapshotUrl(fmt) {
    const s = $("stockStockistFilter").value;
    return `/api/snapshot?fmt=${fmt}${s ? `&stockist_id=${s}` : ""}`;
  }
  $("btnSnapHtml").addEventListener("click", () => { flashLoader("Preparing HTML..."); window.location = snapshotUrl("html"); });
  $("btnSnapPdf").addEventListener("click", () => { flashLoader("Preparing PDF..."); window.location = snapshotUrl("pdf"); });
  $("btnSnapCsv").addEventListener("click", () => { flashLoader("Preparing CSV..."); window.location = snapshotUrl("csv"); });
  $("btnSnapShare").addEventListener("click", async () => {
    showLoader("Preparing snapshot...", true);
    let loaderReleased = false;
    const releaseOnce = () => { if (!loaderReleased) { loaderReleased = true; hideLoader(); } };
    try {
      const blob = await (await fetch(snapshotUrl("html"))).blob();
      const file = new File([blob], `inventory_snapshot_${todayISO()}.html`, { type: "text/html" });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        releaseOnce();
        await navigator.share({ title: "Stock Snapshot", files: [file] });
      } else {
        window.location = snapshotUrl("html");
        toast("Snapshot downloaded");
      }
    } catch (err) {
      if (err.name !== "AbortError") toast(err.message, true);
    } finally {
      releaseOnce();
    }
  });

  // ---------- New Bill & Edit Bill ----------
  function prepareNewBillTab() {
    if (!$("nbDate").value) $("nbDate").value = todayISO();
    if ($("nbStockist").value) loadStockistLots($("nbStockist").value);
  }
  $("nbStockist").addEventListener("change", () => loadStockistLots($("nbStockist").value));

  async function loadStockistLots(stockistId) {
    state.stockistLots = [];
    $("nbItemsList").innerHTML = "";
    $("btnAddBillLine").disabled = !stockistId;
    recalcBillTotals();
    if (!stockistId) return;
    const groups = await api(`/api/inventory?stockist_id=${stockistId}&exclude_expired=true`);
    groups.forEach((g) => g.lots.forEach((l) => state.stockistLots.push({ ...l, product_name: g.canonical_name })));
    if (state.stockistLots.length) addBillLine();
    else toast("No unexpired stock for this stockist.", true);
  }

  function buildLotOptionsHtml(lots, selectedLotId = null) {
    return lots.map((l) => `<option value="${l.lot_id}" ${Number(l.lot_id) === Number(selectedLotId) ? "selected" : ""} data-mrp="${l.mrp}" data-ptr="${l.sale_rate}" data-gst="${l.gst_pct}" data-max="${l.available_qty}" data-expstat="${l.expiry_status || ""}" data-exp="${esc(l.expiry_norm || "")}">
      ${esc(l.product_name)} | B:${esc(l.batch_no || "-")} | Exp:${esc(l.expiry_norm || "-")} | Qty:${fmtQty(l.available_qty)}
    </option>`).join("");
  }

  function appendBillItemCard(containerId, lots, recalcFn, preset = null) {
    const container = $(containerId);
    const card = document.createElement("div");
    card.className = "item-card";
    card.innerHTML = `
      <div class="item-card-head">
        <strong class="item-card-num">Item</strong>
        <button type="button" class="btn btn-sm btn-danger b-del">Remove</button>
      </div>
      <div class="item-card-grid">
        <label class="field span-full">Product / Lot
          <select class="b-lot">${buildLotOptionsHtml(lots, preset?.lot_id)}</select>
          <span class="b-expwarn small" style="color:var(--amber);font-weight:700;display:none"></span>
        </label>
        <label class="field">Qty
          <input class="b-qty" type="number" step="0.01" min="0.01" value="${esc(preset?.qty ?? 1)}">
        </label>
        <label class="field">Bonus %
          <input class="b-bon" type="number" step="0.01" min="0" max="100" value="${esc(preset?.bonus_pct ?? 0)}" placeholder="0">
        </label>
        <label class="field">MRP (&#8377;)
          <input class="b-mrp" type="number" step="0.01" min="0" value="${esc(preset?.mrp_snapshot ?? 0)}">
        </label>
        <label class="field">PTR (&#8377;)
          <input class="b-ptr" type="number" step="0.01" min="0" value="${esc(preset?.ptr ?? 0)}">
        </label>
        <label class="field">Disc %
          <input class="b-disc" type="number" step="0.01" min="0" max="100" value="${esc(preset?.discount_pct ?? 0)}">
        </label>
        <label class="field">GST %
          <input class="b-gst" type="number" step="0.01" min="0" value="${esc(preset?.gst_pct ?? 0)}">
        </label>
      </div>
      <div class="item-card-foot">
        <span class="muted">Amount</span>
        <strong class="num b-amt">&#8377;0.00</strong>
      </div>
    `;
    const updateExpWarn = () => {
      const opt = card.querySelector(".b-lot").selectedOptions[0];
      const el = card.querySelector(".b-expwarn");
      if (!el || !opt) return;
      if (opt.dataset.expstat === "NEAR_EXPIRY") {
        el.textContent = `Near expiry (${opt.dataset.exp}) — inform party before billing`;
        el.style.display = "block";
      } else {
        el.style.display = "none";
      }
    };
    const syncDefaults = () => {
      const opt = card.querySelector(".b-lot").selectedOptions[0];
      if (!opt) return;
      card.querySelector(".b-mrp").value = opt.dataset.mrp || 0;
      card.querySelector(".b-ptr").value = opt.dataset.ptr || 0;
      card.querySelector(".b-gst").value = opt.dataset.gst || 0;
      updateExpWarn();
      recalcFn();
    };
    card.querySelector(".b-lot").addEventListener("change", syncDefaults);
    updateExpWarn();
    [".b-qty", ".b-bon", ".b-mrp", ".b-ptr", ".b-disc", ".b-gst"].forEach((sel) => card.querySelector(sel).addEventListener("input", recalcFn));
    card.querySelector(".b-del").addEventListener("click", () => { card.remove(); renumberCards(`#${containerId}`); recalcFn(); });
    container.appendChild(card);
    renumberCards(`#${containerId}`);
    if (!preset) syncDefaults();
    else recalcFn();
  }

  function addBillLine() {
    if (!state.stockistLots.length) return toast("No available stock.", true);
    appendBillItemCard("nbItemsList", state.stockistLots, recalcBillTotals);
  }
  $("btnAddBillLine").addEventListener("click", addBillLine);

  function computeItemsTotals(containerSelector) {
    let sub = 0, bon = 0, disc = 0, tax = 0;
    document.querySelectorAll(`${containerSelector} .item-card`).forEach((card) => {
      const c = calcLine(
        Number(card.querySelector(".b-qty").value || 0),
        Number(card.querySelector(".b-ptr").value || 0),
        Number(card.querySelector(".b-bon").value || 0),
        Number(card.querySelector(".b-disc").value || 0),
        Number(card.querySelector(".b-gst").value || 0)
      );
      card.querySelector(".b-amt").textContent = money(c.total);
      sub += c.gross; bon += c.bonusAmt; disc += c.discAmt; tax += c.taxAmt;
    });
    return { sub, bon, disc, tax, net: sub - bon - disc + tax };
  }

  function recalcBillTotals() {
    const t = computeItemsTotals("#nbItemsList");
    $("nbSubtotal").textContent = money(t.sub);
    $("nbBonus").textContent = "- " + money(t.bon);
    $("nbDiscount").textContent = "- " + money(t.disc);
    $("nbTax").textContent = money(t.tax);
    $("nbNet").textContent = money(t.net);
  }

  function readBillItems(containerSelector) {
    const items = [];
    document.querySelectorAll(`${containerSelector} .item-card`).forEach((card) => {
      items.push({
        lot_id: Number(card.querySelector(".b-lot").value),
        qty: Number(card.querySelector(".b-qty").value || 0),
        bonus_pct: Number(card.querySelector(".b-bon").value || 0),
        mrp: Number(card.querySelector(".b-mrp").value || 0),
        ptr: Number(card.querySelector(".b-ptr").value || 0),
        discount_pct: Number(card.querySelector(".b-disc").value || 0),
        gst_pct: Number(card.querySelector(".b-gst").value || 0),
      });
    });
    return items;
  }

  function toggleNewBillPaidFields() {
    const show = $("nbHasPaid").checked;
    $("nbPaidWrap").style.display = show ? "flex" : "none";
    $("nbPayMethodWrap").style.display = show ? "flex" : "none";
    if (!show) $("nbPaid").value = "0";
  }
  $("nbHasPaid").addEventListener("change", toggleNewBillPaidFields);

  $("btnCreateBill").addEventListener("click", async () => {
    const stockistId = Number($("nbStockist").value || 0);
    const partyName = readCombo($("nbPartySel"), $("nbParty"));
    if (!stockistId) return toast("Select a stockist.", true);
    if (!partyName) return toast("Select or enter party name.", true);
    const items = readBillItems("#nbItemsList");
    if (!items.length) return toast("Add at least one item.", true);
    const hasPaid = $("nbHasPaid").checked;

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
          tax_mode: $("nbTaxMode").value,
          amount_paid: hasPaid ? Number($("nbPaid").value || 0) : 0,
          payment_method: hasPaid ? $("nbPayMethod").value : "Cash",
          notes: $("nbNotes").value.trim(),
          items,
        }),
      });
      toast(`Created ${bill.bill_number}`);
      $("nbPartySel").value = ""; $("nbParty").value = ""; $("nbParty").style.display = "none";
      $("nbClinic").value = ""; $("nbPhone").value = "";
      $("nbHasPaid").checked = false; toggleNewBillPaidFields(); $("nbNotes").value = "";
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
    const msg = `ESTIMATED BILL\nBill No: ${bill.bill_number}\nDate: ${bill.bill_date}\nStockist: ${bill.stockist_name}\nParty: ${bill.party_name}\nTotal: ${money(bill.net_total)}\nPaid: ${money(bill.amount_paid)}\nDue: ${money(bill.balance_due)}\nStatus: ${bill.payment_status}`;
    showLoader("Preparing PDF...", true);
    let loaderReleased = false;
    const releaseOnce = () => { if (!loaderReleased) { loaderReleased = true; hideLoader(); } };
    try {
      const blob = await (await fetch(pdfUrl)).blob();
      const file = new File([blob], `${bill.bill_number}_ESTIMATED_BILL.pdf`, { type: "application/pdf" });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        releaseOnce();
        await navigator.share({ title: bill.bill_number, text: msg, files: [file] });
        return;
      }
    } catch (err) {
      if (err.name === "AbortError") return;
    } finally {
      releaseOnce();
    }
    const a = document.createElement("a");
    a.href = pdfUrl;
    a.download = `${bill.bill_number}_ESTIMATED_BILL.pdf`;
    a.click();
    const digits = (bill.party_phone || "").replace(/\D/g, "");
    window.open(digits ? `https://wa.me/${digits}?text=${encodeURIComponent(msg)}` : `https://wa.me/?text=${encodeURIComponent(msg)}`, "_blank", "noopener");
    toast("PDF downloaded — attach in WhatsApp");
  }

  // ---------- Bill Modal ----------
  function openBillModal(bill) {
    const revNo = Number(bill.revision_no || 1);
    const creditNotes = bill.credit_notes || [];
    const creditTotal = Number(bill.credit_total || 0);
    const gstSummary = bill.gst_summary || [];
    const hasReturnable = !bill.is_void && (bill.items || []).some((it) => Number(it.returnable_qty ?? it.qty) > 0);
    const gstRows = gstSummary.map((g) => bill.tax_mode === "INTER"
      ? `<tr><td data-label="GST%">${g.gst_pct}%</td><td data-label="Taxable" class="num">${money(g.taxable)}</td><td data-label="IGST" class="num">${money(g.igst)}</td><td data-label="Tax" class="num">${money(g.total_tax)}</td></tr>`
      : `<tr><td data-label="GST%">${g.gst_pct}%</td><td data-label="Taxable" class="num">${money(g.taxable)}</td><td data-label="CGST" class="num">${money(g.cgst)}</td><td data-label="SGST" class="num">${money(g.sgst)}</td><td data-label="Tax" class="num">${money(g.total_tax)}</td></tr>`
    ).join("");

    const rows = (bill.items || []).map((it) => `<tr>
      <td data-label="Product">${esc(it.product_name_snapshot)}<div class="small muted">${esc([it.hsn_snapshot ? "HSN " + it.hsn_snapshot : "", it.pack_snapshot || "", it.source_company_name || "-"].filter(Boolean).join(" • "))}</div></td>
      <td data-label="Batch" class="mono">${esc(it.batch_no_snapshot || "-")}</td>
      <td data-label="Expiry">${esc(it.expiry_snapshot || "-")}</td>
      <td data-label="Qty" class="num">${fmtQty(it.qty)}${it.returned_qty > 0 ? `<div class="small" style="color:var(--red)">-${fmtQty(it.returned_qty)} ret</div>` : ""}</td>
      <td data-label="Bonus%" class="num">${Number(it.bonus_pct || 0)}%</td>
      <td data-label="MRP" class="num">${money(it.mrp_snapshot)}</td>
      <td data-label="PTR" class="num">${money(it.ptr ?? it.rate)}</td>
      <td data-label="Amount" class="num">${money(it.line_total)}</td>
    </tr>`).join("");

    const payments = bill.payments || [];
    const reversedIds = new Set(payments.filter((p) => p.reverses_payment_id).map((p) => Number(p.reverses_payment_id)));
    const payRows = payments.map((p) => {
      const canRev = !bill.is_void && !p.is_reversal && Number(p.amount) > 0 && !reversedIds.has(Number(p.payment_id));
      return `<tr class="${p.is_reversal ? "rev-row" : ""}">
        <td data-label="#" class="mono">#${p.payment_id}</td>
        <td data-label="Date">${esc(p.date)}</td>
        <td data-label="Method">${esc(p.method || "-")}</td>
        <td data-label="Note" class="small">${esc([p.reference, p.note].filter(Boolean).join(" — ") || "-")}</td>
        <td data-label="Amount" class="num"><strong>${p.amount >= 0 ? "" : "-"}${money(Math.abs(p.amount))}</strong></td>
        <td data-label="Paid" class="num">${money(p.running_paid)}</td>
        <td data-label="Due" class="num">${money(p.running_due)}</td>
        <td data-label="By" class="small muted">${esc(p.recorded_by || "-")}</td>
        <td data-label="">${canRev ? `<button class="btn btn-sm btn-danger" data-revpay="${p.payment_id}">Reverse</button>` : ""}</td>
      </tr>`;
    }).join("");

    const modLogs = (bill.modification_log || []).slice().reverse().map((m) => `
      <div class="mod-log-item">
        <div><strong>Rev #${m.revision_no}</strong> &bull; ${esc((m.modified_at || "").slice(0, 16).replace("T", " "))} &bull; ${esc(m.modified_by || "Owner")}</div>
        <div class="muted">${esc(m.reason)}</div>
        <ul>${(m.changes || []).map((c) => `<li>${esc(c)}</li>`).join("")}</ul>
      </div>`).join("");

    openModal(`${bill.bill_number}${revNo > 1 ? ` (R${revNo})` : ""}`, `
      <div class="grid grid-4" style="margin-bottom:10px">
        <div class="rc-kv"><small>Stockist</small><strong>${esc(bill.stockist_name)}</strong></div>
        <div class="rc-kv"><small>Party</small><strong>${esc(bill.party_name)} ${esc(bill.party_clinic || "")}</strong></div>
        <div class="rc-kv"><small>Date</small><span>${esc(bill.bill_date)}</span></div>
        <div class="rc-kv"><small>Status</small><span><span class="badge badge-${bill.payment_status.toLowerCase()}">${esc(bill.payment_status)}</span></span></div>
      </div>

      <table class="m-tbl" style="margin-bottom:12px">
        <thead><tr><th>Product</th><th>Batch</th><th>Exp</th><th class="num">Qty</th><th class="num">Bonus%</th><th class="num">MRP</th><th class="num">PTR</th><th class="num">Amount</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>

      <div class="totals-box" style="margin-bottom:12px">
        <div class="row"><span>Subtotal</span><span>${money(bill.subtotal)}</span></div>
        <div class="row"><span>Bonus</span><span style="color:var(--green)">- ${money(bill.bonus_total || 0)}</span></div>
        <div class="row"><span>Discount</span><span>- ${money(bill.discount_total)}</span></div>
        <div class="row"><span>GST</span><span>${money(bill.tax_total)}</span></div>
        <div class="row grand"><span>Total</span><span>${money(bill.net_total)}</span></div>
        ${creditTotal > 0 ? `<div class="row"><span>Credit Notes</span><span style="color:var(--red)">- ${money(creditTotal)}</span></div><div class="row"><span>Adjusted Payable</span><strong>${money(bill.effective_net ?? Math.max(bill.net_total - creditTotal, 0))}</strong></div>` : ""}
        <div class="row"><span>Paid</span><strong style="color:var(--green)">${money(bill.amount_paid)}</strong></div>
        <div class="row"><span>Due</span><strong style="color:var(--red)">${money(bill.balance_due)}</strong></div>
      </div>

      ${gstSummary.length ? `<div class="sec-block"><h3><span>GST Breakup (${bill.tax_mode === "INTER" ? "IGST" : "CGST + SGST"})</span></h3><table class="m-tbl"><thead><tr><th>GST%</th><th class="num">Taxable</th>${bill.tax_mode === "INTER" ? `<th class="num">IGST</th>` : `<th class="num">CGST</th><th class="num">SGST</th>`}<th class="num">Tax</th></tr></thead><tbody>${gstRows}</tbody></table></div>` : ""}

      <div class="record-card-actions" style="border-top:none;padding-top:8px">
        <a class="btn btn-primary btn-sm" href="/api/sales/${bill.bill_id}/pdf" target="_blank" rel="noopener">Print PDF</a>
        <a class="btn btn-sm" href="/api/sales/${bill.bill_id}/pdf" download="${esc(bill.bill_number)}_ESTIMATED_BILL.pdf">Download</a>
        <button class="btn btn-whatsapp btn-sm" id="btnShareWaModal">WhatsApp</button>
        ${hasReturnable ? `<button class="btn btn-sm" id="btnReturnBill">Return / CN</button>` : ""}
        ${!bill.is_void && !creditNotes.length ? `<button class="btn btn-soft btn-sm" id="btnEditBillModal">Edit</button>` : ""}
        ${!bill.is_void ? `<button class="btn btn-danger btn-sm" id="btnVoidBill">Void</button>` : ""}
      </div>
      ${bill.is_void ? `<div class="banner banner-err" style="margin-top:10px">Voided: ${esc(bill.void_reason)}</div>` : ""}

      ${creditNotes.length ? `<div class="sec-block"><h3><span>Credit Notes / Returns</span><span class="badge badge-void">${creditNotes.length}</span></h3>${creditNotes.map((cn) => `<div class="mod-log-item"><div><strong class="mono">${esc(cn.cn_number)}</strong> &bull; ${esc(cn.date)} &bull; <strong style="color:var(--red)">-${money(cn.amount)}</strong></div><div class="muted">${esc(cn.reason)}</div><ul>${(cn.items || []).map((it) => `<li>${esc(it.product_name)} &times; ${fmtQty(it.qty)} (${esc(it.condition)}) — ${money(it.credit_amount)}</li>`).join("")}</ul></div>`).join("")}</div>` : ""}

      <div class="sec-block">
        <h3><span>Payments</span><span class="badge badge-unknown">${payments.length}</span></h3>
        ${payments.length ? `<table class="m-tbl" style="margin-bottom:10px">
          <thead><tr><th>#</th><th>Date</th><th>Method</th><th>Note</th><th class="num">Amount</th><th class="num">Paid</th><th class="num">Due</th><th>By</th><th></th></tr></thead>
          <tbody>${payRows}</tbody>
        </table>` : `<div class="muted" style="margin-bottom:10px">No payments yet.</div>`}

        ${!bill.is_void ? `
        <div class="grid grid-2" style="background:var(--surface-alt);padding:12px;border-radius:10px;border:1px solid var(--border)">
          <label class="field">Amount (&#8377;)<input id="payAmt" type="number" step="0.01" min="0.01" placeholder="${bill.balance_due > 0 ? bill.balance_due.toFixed(2) : "0.00"}"></label>
          <label class="field">Date<input id="payDate" type="date" value="${todayISO()}"></label>
          <label class="field">Method<select id="payMethod"><option>Cash</option><option>UPI</option><option>Bank/NEFT</option><option>Cheque</option><option>Card</option><option>Other</option></select></label>
          <label class="field">Ref / UTR<input id="payRef" placeholder="Optional"></label>
          <label class="field span-full">Note<input id="payNote" placeholder="Optional"></label>
          <div class="span-full" style="display:flex;justify-content:flex-end">
            <button class="btn btn-primary" id="btnAddPayment">Add Payment</button>
          </div>
        </div>` : ""}
      </div>

      <div class="sec-block">
        <h3><span>Edit Log</span><span class="badge badge-teal">R${revNo}</span></h3>
        ${modLogs || `<div class="muted">No edits yet.</div>`}
      </div>
    `);

    $("btnShareWaModal").addEventListener("click", () => shareBillWhatsApp(bill));
    $("btnReturnBill")?.addEventListener("click", () => openSaleReturnModal(bill));
    $("btnEditBillModal")?.addEventListener("click", () => openEditBillModal(bill));
    $("btnAddPayment")?.addEventListener("click", async () => {
      const amt = Number($("payAmt").value || 0);
      if (amt <= 0) return toast("Enter amount > 0.", true);
      try {
        const updated = await api(`/api/sales/${bill.bill_id}/payments`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ amount: amt, date: $("payDate").value, method: $("payMethod").value, reference: $("payRef").value, note: $("payNote").value }),
        });
        toast("Payment added");
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) { toast(err.message, true); }
    });
    $("modalBody").querySelectorAll("[data-revpay]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const reason = prompt("Reason for reversing this payment?");
        if (!reason) return;
        try {
          const updated = await api(`/api/sales/${bill.bill_id}/payments/${btn.dataset.revpay}/reverse`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reason }),
          });
          toast("Payment reversed");
          openBillModal(updated);
          loadRegister();
          loadHomeKpis();
        } catch (err) { toast(err.message, true); }
      })
    );
    $("btnVoidBill")?.addEventListener("click", async () => {
      const reason = prompt("Reason for voiding this bill?");
      if (!reason) return;
      try {
        const updated = await api(`/api/sales/${bill.bill_id}/void`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason }),
        });
        toast("Bill voided");
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) { toast(err.message, true); }
    });
  }

  function openSaleReturnModal(bill) {
    const returnable = (bill.items || []).filter((it) => Number(it.returnable_qty ?? it.qty) > 0);
    openModal(`Sale Return / Credit Note — ${bill.bill_number}`, `
      <div class="stack-list" id="cnItemsList" style="margin-bottom:12px">
        ${returnable.map((it) => `
          <div class="item-card" data-sid="${it.sale_item_id}">
            <div class="item-card-head">
              <strong>${esc(it.product_name_snapshot)} <span class="mono small muted">(${esc(it.batch_no_snapshot || "-")})</span></strong>
              <span class="badge badge-unknown">Max: ${fmtQty(it.returnable_qty ?? it.qty)}</span>
            </div>
            <div class="grid grid-2">
              <label class="field">Return Qty<input class="cn-qty" type="number" step="0.01" min="0" max="${esc(it.returnable_qty ?? it.qty)}" value="0"></label>
              <label class="field">Condition<select class="cn-cond"><option value="SALEABLE">Saleable (back to stock)</option><option value="DAMAGED">Damaged (auto write-off)</option><option value="EXPIRED">Expired (auto write-off)</option></select></label>
            </div>
          </div>`).join("")}
      </div>
      <label class="field" style="margin-bottom:12px">Reason *<input id="cnReason" placeholder="Unsold / damaged / near expiry"></label>
      <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap">
        <button class="btn" id="btnCnCancel">Cancel</button>
        <button class="btn btn-primary" id="btnCnSave">Issue Credit Note</button>
      </div>
    `);
    $("btnCnCancel").addEventListener("click", () => openBillModal(bill));
    $("btnCnSave").addEventListener("click", async () => {
      const reason = $("cnReason").value.trim();
      if (!reason) return toast("Enter a return reason.", true);
      const items = [];
      document.querySelectorAll("#cnItemsList .item-card").forEach((card) => {
        const qty = Number(card.querySelector(".cn-qty").value || 0);
        if (qty > 0) items.push({ sale_item_id: Number(card.dataset.sid), qty, condition: card.querySelector(".cn-cond").value });
      });
      if (!items.length) return toast("Enter qty > 0 for at least one item.", true);
      try {
        const updated = await api(`/api/sales/${bill.bill_id}/returns`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items, reason }),
        });
        toast("Credit note issued");
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) { toast(err.message, true); }
    });
  }

  async function openEditBillModal(bill) {
    const groups = await api(`/api/inventory?stockist_id=${bill.stockist_id}&include_zero=true`);
    const lotMap = new Map();
    groups.forEach((g) => g.lots.forEach((l) => lotMap.set(Number(l.lot_id), { ...l, product_name: g.canonical_name })));
    const allLots = Array.from(lotMap.values());

    openModal(`Edit ${bill.bill_number}`, `
      <div class="grid grid-2" style="margin-bottom:12px">
        <label class="field">Party
          <select id="edPartySel"></select>
          <input id="edParty" class="combo-input" placeholder="New party name" style="display:none">
        </label>
        <label class="field">Clinic / Firm / Place<input id="edClinic" value="${esc(bill.party_clinic || "")}"></label>
        <label class="field">Party WhatsApp<input id="edPhone" value="${esc(bill.party_phone || "")}"></label>
        <label class="field">Date<input id="edDate" type="date" value="${esc(bill.bill_date)}"></label>
        <label class="field span-full">Notes<input id="edNotes" value="${esc(bill.notes || "")}"></label>
      </div>
      <div class="toolbar">
        <strong>Items</strong>
        <button class="btn btn-sm btn-soft" id="btnEdAddRow">+ Add Item</button>
      </div>
      <div id="edItemsList" class="item-cards" style="margin-bottom:12px"></div>
      <div class="totals-box" style="margin-bottom:12px">
        <div class="row"><span>Subtotal</span><strong id="edSub">&#8377;0.00</strong></div>
        <div class="row"><span>Bonus</span><span id="edBon" style="color:var(--green)">- &#8377;0.00</span></div>
        <div class="row"><span>Discount</span><span id="edDisc">- &#8377;0.00</span></div>
        <div class="row"><span>GST</span><span id="edTax">&#8377;0.00</span></div>
        <div class="row grand"><span>Total</span><span id="edNet">&#8377;0.00</span></div>
      </div>
      <label class="field" style="margin-bottom:12px">Reason *
        <input id="edReason" placeholder="What changed?">
      </label>
      <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap">
        <button class="btn" id="btnEdCancel">Cancel</button>
        <button class="btn btn-primary" id="btnEdSave">Save Edit</button>
      </div>
    `);

    populateCombo($("edPartySel"), $("edParty"), (state.meta.parties || []).map((p) => p.name), bill.party_name || "", "Select party...", "+ New party...");
    wireCombo($("edPartySel"), $("edParty"), (val) => {
      if (!val || val === NEW_OPT) return;
      const m = (state.meta.parties || []).find((p) => normName(p.name) === normName(val));
      if (m) { $("edClinic").value = m.clinic_name || ""; $("edPhone").value = m.phone || ""; }
    });
    const recalcEd = () => {
      const t = computeItemsTotals("#edItemsList");
      $("edSub").textContent = money(t.sub);
      $("edBon").textContent = "- " + money(t.bon);
      $("edDisc").textContent = "- " + money(t.disc);
      $("edTax").textContent = money(t.tax);
      $("edNet").textContent = money(t.net);
    };
    (bill.items || []).forEach((it) => appendBillItemCard("edItemsList", allLots, recalcEd, it));
    $("btnEdAddRow").addEventListener("click", () => appendBillItemCard("edItemsList", allLots, recalcEd));
    $("btnEdCancel").addEventListener("click", () => openBillModal(bill));
    $("btnEdSave").addEventListener("click", async () => {
      const reason = $("edReason").value.trim();
      if (!reason) return toast("Enter a reason.", true);
      const items = readBillItems("#edItemsList");
      if (!items.length) return toast("Add at least one item.", true);
      $("btnEdSave").disabled = true;
      try {
        const updated = await api(`/api/sales/${bill.bill_id}`, {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            party_name: readCombo($("edPartySel"), $("edParty")),
            party_clinic: $("edClinic").value.trim(),
            party_phone: $("edPhone").value.trim(),
            bill_date: $("edDate").value,
            notes: $("edNotes").value,
            reason, items,
          }),
        });
        toast(`Saved R${updated.revision_no}`);
        openBillModal(updated);
        loadRegister();
        loadHomeKpis();
      } catch (err) {
        toast(err.message, true);
        $("btnEdSave").disabled = false;
      }
    });
  }

  // ---------- Register ----------
  let regDefaultsApplied = false;
  function ensureRegMonthDefaults() {
    if (regDefaultsApplied) return;
    regDefaultsApplied = true;
    const now = new Date();
    const y = now.getFullYear();
    const m = now.getMonth() + 1;
    const lastDay = new Date(y, m, 0).getDate();
    const mm = String(m).padStart(2, "0");
    if (!$("regFrom").value) $("regFrom").value = `${y}-${mm}-01`;
    if (!$("regTo").value) $("regTo").value = `${y}-${mm}-${String(lastDay).padStart(2, "0")}`;
  }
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
    ensureRegMonthDefaults();
    const res = await api(`/api/sales?${regQuery()}`);
    const s = res.summary;
    $("regStats").innerHTML = `
      <div class="stat-card"><small>Bills</small><strong>${s.count}</strong></div>
      <div class="stat-card"><small>Billed</small><strong>${money(s.total_billed)}</strong></div>
      <div class="stat-card"><small>Paid</small><strong style="color:var(--green)">${money(s.total_paid)}</strong></div>
      <div class="stat-card"><small>Due</small><strong style="color:var(--red)">${money(s.total_due)}</strong></div>
    `;
    $("regList").innerHTML = res.bills.length
      ? res.bills.map((b) => `
        <div class="record-card">
          <div class="record-card-top">
            <div>
              <div class="record-card-title">${esc(b.party_name)}${b.revision_no > 1 ? ` <span class="badge badge-teal">R${b.revision_no}</span>` : ""}</div>
              <div class="small muted mono">${esc(b.bill_number)} &bull; ${esc(b.bill_date)}</div>
            </div>
            <span class="badge badge-${b.payment_status.toLowerCase()}">${esc(b.payment_status)}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Stockist</small><span>${esc(b.stockist_name)}</span></div>
            <div class="rc-kv"><small>Items</small><span>${b.item_count}</span></div>
            <div class="rc-kv"><small>Total</small><strong>${money(b.net_total)}</strong></div>
            <div class="rc-kv"><small>Paid</small><span>${money(b.amount_paid)} (${b.payment_count || 0})</span></div>
            <div class="rc-kv"><small>Due</small><strong style="color:${b.balance_due > 0 ? "var(--red)" : "var(--text)"}">${money(b.balance_due)}</strong></div>
          </div>
          <div class="record-card-actions">
            <button class="btn btn-sm" data-openbill="${b.bill_id}">View</button>
            <button class="btn btn-sm btn-whatsapp" data-wabill="${b.bill_id}">WhatsApp</button>
          </div>
        </div>`).join("")
      : `<div class="empty-state"><h4>No bills yet</h4><p>Create one from the Bill tab.</p></div>`;

    $("regList").querySelectorAll("[data-openbill]").forEach((btn) =>
      btn.addEventListener("click", async () => openBillModal(await api(`/api/sales/${btn.dataset.openbill}`)))
    );
    $("regList").querySelectorAll("[data-wabill]").forEach((btn) =>
      btn.addEventListener("click", async () => shareBillWhatsApp(await api(`/api/sales/${btn.dataset.wabill}`)))
    );
  }
  $("btnRegRefresh").addEventListener("click", loadRegister);
  $("btnRegCsv").addEventListener("click", () => { flashLoader("Preparing CSV..."); window.location = `/api/sales/export/csv?${regQuery()}`; });

  // ---------- Analytics ----------
  function fmtShort(v) {
    const n = Number(v || 0);
    if (n >= 100000) return "\u20B9" + (n / 100000).toFixed(1) + "L";
    if (n >= 1000) return "\u20B9" + (n / 1000).toFixed(1) + "k";
    return "\u20B9" + n.toFixed(0);
  }

  function renderSalesChart(monthly) {
    const box = $("anChartBox");
    if (!monthly || !monthly.length) {
      box.innerHTML = `<div class="muted" style="padding:10px 0">No sales data yet.</div>`;
      return;
    }
    const W = 640, H = 200, padL = 52, padR = 12, padT = 14, padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxVal = Math.max(...monthly.map((m) => Math.max(m.sale, m.due)), 1);
    const slotW = plotW / monthly.length;
    const barW = Math.max(Math.min(slotW * 0.34, 22), 5);
    const ticks = [0, 0.5, 1].map((t) => {
      const y = padT + plotH * (1 - t);
      return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e2e8f0" stroke-width="1"/>` +
             `<text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="#64748b">${esc(fmtShort(maxVal * t))}</text>`;
    }).join("");
    const bars = monthly.map((m, i) => {
      const cx = padL + slotW * (i + 0.5);
      const hSale = (m.sale / maxVal) * plotH;
      const hDue = (m.due / maxVal) * plotH;
      const label = monthly.length <= 12 ? m.month.slice(2) : (i % 2 === 0 ? m.month.slice(2) : "");
      return `
        <rect x="${(cx - barW - 1).toFixed(1)}" y="${(padT + plotH - hSale).toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(hSale, 0).toFixed(1)}" rx="3" fill="#0d9488"><title>${esc(m.month)} Sale: ${money(m.sale)}</title></rect>
        <rect x="${(cx + 1).toFixed(1)}" y="${(padT + plotH - hDue).toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(hDue, 0).toFixed(1)}" rx="3" fill="#e11d48"><title>${esc(m.month)} Due: ${money(m.due)}</title></rect>
        ${label ? `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="#64748b">${esc(label)}</text>` : ""}
      `;
    }).join("");
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Monthly sales and pending due chart">${ticks}${bars}</svg>`;
  }

  async function loadAnalytics() {
    const p = new URLSearchParams();
    if ($("anStockist").value) p.set("stockist_id", $("anStockist").value);
    p.set("low_stock", $("anLowStock").value || "10");
    p.set("expiring_days", $("anExpDays").value || "90");
    p.set("months", $("anMonths").value);
    const data = await api(`/api/analytics?${p}`);
    const s = data.summary;

    $("anKpis").innerHTML = `
      <div class="stat-card"><small>Total Sale</small><strong>${money(s.cumulative_sale)}</strong><span class="stat-sub">${s.total_bills} bills</span></div>
      <div class="stat-card"><small>Total Due</small><strong style="color:${s.cumulative_due > 0 ? "var(--red)" : "var(--green)"}">${money(s.cumulative_due)}</strong><span class="stat-sub">${s.pending_bills_count} pending</span></div>
      <div class="stat-card"><small>This Month</small><strong>${money(s.current_month_sale)}</strong><span class="stat-sub">Due: ${money(s.current_month_due)}</span></div>
      <div class="stat-card"><small>Expiry Risk</small><strong style="color:${s.expiry_risk_value > 0 ? "var(--amber)" : "var(--text)"}">${money(s.expiry_risk_value)}</strong><span class="stat-sub">${s.expired_count} expired</span></div>
    `;

    renderSalesChart(data.monthly);

    const monthlyDesc = (data.monthly || []).slice().reverse();
    $("anMonthlyList").innerHTML = monthlyDesc.length
      ? monthlyDesc.map((m) => `
        <div class="record-card">
          <div class="record-card-top">
            <div class="record-card-title mono">${esc(m.month)}</div>
            <span class="badge ${m.due > 0 ? "badge-unpaid" : "badge-paid"}">${m.pending_bills_count} pending / ${m.bills_count} bills</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Sale</small><strong>${money(m.sale)}</strong></div>
            <div class="rc-kv"><small>Paid</small><span style="color:var(--green)">${money(m.paid)}</span></div>
            <div class="rc-kv"><small>Due</small><strong style="color:${m.due > 0 ? "var(--red)" : "var(--text)"}">${money(m.due)}</strong></div>
            <div class="rc-kv"><small>Cum. Sale</small><span>${money(m.cumulative_sale)}</span></div>
            <div class="rc-kv"><small>Cum. Due</small><span>${money(m.cumulative_due)}</span></div>
          </div>
        </div>`).join("")
      : `<div class="muted">No monthly sales yet.</div>`;

    $("anLowBadge").textContent = String((data.low_stock || []).length);
    $("anLowStockList").innerHTML = (data.low_stock || []).length
      ? data.low_stock.map((item) => `
        <div class="record-card">
          <div class="record-card-top">
            <div class="record-card-title">${esc(item.product_name)}</div>
            <span class="badge ${item.status === "OUT" ? "badge-expired" : "badge-near_expiry"}">${item.status === "OUT" ? "OUT" : "LOW"}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Sellable Qty</small><strong>${fmtQty(item.available_qty)}</strong></div>
            <div class="rc-kv"><small>Expired Qty</small><span style="color:${item.expired_qty > 0 ? "var(--red)" : "inherit"}">${fmtQty(item.expired_qty || 0)}</span></div>
            <div class="rc-kv"><small>Sold (90d)</small><span>${fmtQty(item.sold_90d)}</span></div>
            <div class="rc-kv"><small>Est. Days Left</small><span>${item.days_left !== null ? item.days_left + "d" : "—"}</span></div>
          </div>
        </div>`).join("")
      : `<div class="muted">All products are above threshold.</div>`;

    $("anExpBadge").textContent = String((data.expiring || []).length);
    $("anExpiryStats").innerHTML = `
      <div class="stat-card"><small>Expired</small><strong style="color:var(--red)">${s.expired_count}</strong></div>
      <div class="stat-card"><small>&le; 30 Days</small><strong style="color:var(--amber)">${s.expiring_30_count}</strong></div>
      <div class="stat-card"><small>Later Soon</small><strong>${s.expiring_soon_count}</strong></div>
      <div class="stat-card"><small>At Risk</small><strong>${money(s.expiry_risk_value)}</strong></div>
    `;
    $("anExpiryList").innerHTML = (data.expiring || []).length
      ? data.expiring.map((l) => `
        <div class="record-card">
          <div class="record-card-top">
            <div>
              <div class="record-card-title">${esc(l.product_name)}</div>
              <div class="small muted mono">${esc(l.batch_no || "-")} &bull; ${esc(l.stockist_name)}</div>
            </div>
            <span class="badge ${l.bucket === "EXPIRED" ? "badge-expired" : "badge-near_expiry"}">${l.days_left < 0 ? Math.abs(l.days_left) + "d ago" : l.days_left + "d left"}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Expiry</small><span>${esc(l.expiry_norm)}</span></div>
            <div class="rc-kv"><small>Qty</small><strong>${fmtQty(l.available_qty)}</strong></div>
            <div class="rc-kv"><small>Buy Rate</small><span>${money(l.purchase_rate)}</span></div>
            <div class="rc-kv"><small>At Risk</small><strong>${money(l.value_at_risk)}</strong></div>
          </div>
          <div class="record-card-actions">
            <button class="btn btn-sm btn-soft" data-antrace="${l.lot_id}">Trace</button>
            <button class="btn btn-sm btn-danger" data-anwo="${l.lot_id}">Write Off</button>
          </div>
        </div>`).join("")
      : `<div class="muted">No lots expiring within this window.</div>`;
    $("anExpiryList").querySelectorAll("[data-antrace]").forEach((btn) =>
      btn.addEventListener("click", () => openTraceModal(btn.dataset.antrace))
    );
    $("anExpiryList").querySelectorAll("[data-anwo]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const t = await api(`/api/lots/${btn.dataset.anwo}/trace`);
        const lotObj = { ...t.lot, stockist_name: t.origin_document.stockist_name, company_name: t.origin_document.company_name };
        openEditLotModal(lotObj, t.lot.product_name, true);
      })
    );

    const wos = data.write_offs || [];
    const woReasons = data.write_off_by_reason || [];
    $("anWoBadge").textContent = String(s.write_off_count || 0);
    $("anWriteOffStats").innerHTML = `
      <div class="stat-card"><small>Entries</small><strong>${s.write_off_count || 0}</strong></div>
      <div class="stat-card"><small>Qty Removed</small><strong>${fmtQty(s.write_off_qty || 0)}</strong></div>
      <div class="stat-card"><small>Loss Value</small><strong style="color:${(s.write_off_value || 0) > 0 ? "var(--red)" : "var(--text)"}">${money(s.write_off_value || 0)}</strong></div>
      <div class="stat-card"><small>Top Reason</small><strong style="font-size:14px">${woReasons.length ? esc(woReasons[0].reason_code) : "—"}</strong></div>
    `;
    $("anWriteOffList").innerHTML = wos.length
      ? wos.map((w) => `
        <div class="record-card">
          <div class="record-card-top">
            <div>
              <div class="record-card-title">${esc(w.product_name)}</div>
              <div class="small muted mono">${esc(w.batch_no || "-")} &bull; ${esc((w.created_at || "").slice(0, 10))}</div>
            </div>
            <span class="badge badge-void">${esc(w.reason_code)}</span>
          </div>
          <div class="record-card-meta">
            <div class="rc-kv"><small>Qty</small><strong>-${fmtQty(w.qty)}</strong></div>
            <div class="rc-kv"><small>Loss</small><strong style="color:var(--red)">${money(w.loss_value)}</strong></div>
            <div class="rc-kv"><small>Reason</small><span class="small">${esc(w.reason)}</span></div>
          </div>
        </div>`).join("")
      : `<div class="muted">No write-offs yet.</div>`;

    $("anDuePartiesBadge").textContent = String((data.top_due_parties || []).length);
    $("anDuePartiesList").innerHTML = (data.top_due_parties || []).length
      ? data.top_due_parties.map((p) => {
          const digits = (p.party_phone || "").replace(/\D/g, "");
          const msg = `Reminder: Pending balance of ${money(p.due)} across ${p.pending_bills} bill(s). Oldest bill date: ${p.oldest_bill_date}.`;
          const wa = digits ? `https://wa.me/${digits}?text=${encodeURIComponent(msg)}` : `https://wa.me/?text=${encodeURIComponent(msg)}`;
          return `
          <div class="record-card">
            <div class="record-card-top">
              <div class="record-card-title">${esc(p.party_name)}</div>
              <strong style="color:var(--red)">${money(p.due)}</strong>
            </div>
            <div class="record-card-meta">
              <div class="rc-kv"><small>Pending Bills</small><span>${p.pending_bills}</span></div>
              <div class="rc-kv"><small>Oldest Bill</small><span>${esc(p.oldest_bill_date)}</span></div>
              <div class="rc-kv"><small>Age</small><span>${p.oldest_days}d</span></div>
              <div class="rc-kv"><small>WhatsApp</small><span>${esc(p.party_phone || "-")}</span></div>
            </div>
            <div class="record-card-actions">
              <a class="btn btn-sm btn-whatsapp" href="${wa}" target="_blank" rel="noopener">WhatsApp Reminder</a>
            </div>
          </div>`;
        }).join("")
      : `<div class="muted">No pending balances.</div>`;
  }
  $("btnAnApply").addEventListener("click", loadAnalytics);

  // ---------- Master Catalog (Settings) ----------
  function renderCatalog() {
    const comps = state.meta.companies || [];
    const prods = state.meta.products || [];
    const stks = state.meta.stockists || [];
    const ptys = state.meta.parties || [];

    const assignedIds = new Set();
    const compCards = comps.map((c) => {
      const cProds = prods.filter(
        (p) => Number(p.company_id) === Number(c.company_id) || (!p.company_id && normName(p.manufacturer) === normName(c.name))
      );
      cProds.forEach((p) => assignedIds.add(p.product_id));
      return `
        <div class="cat-group">
          <div class="cat-group-head">
            <div>
              <strong>${esc(c.name)}</strong>
              ${(c.phone || c.address) ? `<div class="small muted">${esc([c.phone, c.address].filter(Boolean).join(" • "))}</div>` : ""}
            </div>
            <div class="toolbar-group">
              <button class="btn btn-sm" data-edit-comp="${c.company_id}">Edit</button>
              <button class="btn btn-sm btn-danger" data-del-comp="${c.company_id}">Del</button>
            </div>
          </div>
          <div class="cat-group-body">
            ${cProds.length ? cProds.map((p) => `
              <div class="cat-item">
                <div>
                  <strong>${esc(p.canonical_name)}</strong>
                  ${(p.pack_size || p.hsn_code) ? `<div class="small muted">${esc([p.pack_size, p.hsn_code ? "HSN " + p.hsn_code : ""].filter(Boolean).join(" • "))}</div>` : ""}
                </div>
                <div class="toolbar-group">
                  <button class="btn btn-sm" data-edit-prod="${p.product_id}">Edit</button>
                  <button class="btn btn-sm btn-danger" data-del-prod="${p.product_id}">Del</button>
                </div>
              </div>`).join("") : `<div class="small muted" style="margin-bottom:8px">No products yet.</div>`}
            <div class="grid grid-3" style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border)">
              <input data-ap-name="${c.company_id}" placeholder="New product under ${esc(c.name)}">
              <input data-ap-hsn="${c.company_id}" placeholder="HSN (optional)">
              <div class="inline-add">
                <input data-ap-pack="${c.company_id}" placeholder="Pack (optional)">
                <button class="btn btn-sm btn-soft" data-add-prod="${c.company_id}">+ Add</button>
              </div>
            </div>
          </div>
        </div>`;
    });

    const unassigned = prods.filter((p) => !assignedIds.has(p.product_id));
    if (unassigned.length) {
      compCards.push(`
        <div class="cat-group">
          <div class="cat-group-head"><strong>Unassigned Products</strong></div>
          <div class="cat-group-body">
            ${unassigned.map((p) => `
              <div class="cat-item">
                <div><strong>${esc(p.canonical_name)}</strong></div>
                <div class="toolbar-group">
                  <button class="btn btn-sm" data-edit-prod="${p.product_id}">Edit</button>
                  <button class="btn btn-sm btn-danger" data-del-prod="${p.product_id}">Del</button>
                </div>
              </div>`).join("")}
          </div>
        </div>`);
    }
    $("catCompaniesBox").innerHTML = compCards.join("") || `<div class="small muted">No companies yet.</div>`;

    $("catStockistsBox").innerHTML = stks.length
      ? stks.map((s) => `
        <div class="cat-item">
          <div>
            <strong>${esc(s.name)}</strong>
            ${(s.phone || s.address) ? `<div class="small muted">${esc([s.phone, s.address].filter(Boolean).join(" • "))}</div>` : ""}
          </div>
          <div class="toolbar-group">
            <button class="btn btn-sm" data-edit-stk="${s.stockist_id}">Edit</button>
            <button class="btn btn-sm btn-danger" data-del-stk="${s.stockist_id}">Del</button>
          </div>
        </div>`).join("")
      : `<div class="small muted">No stockists yet.</div>`;

    $("catPartiesBox").innerHTML = ptys.length
      ? ptys.map((p) => `
        <div class="cat-item">
          <div>
            <strong>${esc(p.name)}</strong>
            ${(p.clinic_name || p.phone) ? `<div class="small muted">${esc([p.clinic_name, p.phone].filter(Boolean).join(" • "))}</div>` : ""}
          </div>
          <div class="toolbar-group">
            <button class="btn btn-sm" data-edit-pty="${p.party_id}">Edit</button>
            <button class="btn btn-sm btn-danger" data-del-pty="${p.party_id}">Del</button>
          </div>
        </div>`).join("")
      : `<div class="small muted">No parties yet.</div>`;

    // Wire Company actions
    $("catCompaniesBox").querySelectorAll("[data-add-prod]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const cid = Number(btn.dataset.addProd);
        const nameEl = $("catCompaniesBox").querySelector(`[data-ap-name="${cid}"]`);
        const hsnEl = $("catCompaniesBox").querySelector(`[data-ap-hsn="${cid}"]`);
        const packEl = $("catCompaniesBox").querySelector(`[data-ap-pack="${cid}"]`);
        if (!nameEl.value.trim()) return toast("Enter product name.", true);
        try {
          await api("/api/catalog/products", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: nameEl.value.trim(), company_id: cid, hsn_code: hsnEl.value.trim(), pack_size: packEl.value.trim() }),
          });
          toast("Product added");
          await loadMeta();
        } catch (err) { toast(err.message, true); }
      })
    );
    $("catCompaniesBox").querySelectorAll("[data-edit-comp]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const c = comps.find((x) => Number(x.company_id) === Number(btn.dataset.editComp));
        if (!c) return;
        openModal(`Edit Company`, `
          <div class="grid grid-2">
            <label class="field span-full">Name *<input id="ecName" value="${esc(c.name)}"></label>
            <label class="field">Phone<input id="ecPhone" value="${esc(c.phone || "")}"></label>
            <label class="field">Address<input id="ecAddr" value="${esc(c.address || "")}"></label>
            <label class="field">GSTIN<input id="ecGstin" value="${esc(c.gstin || "")}"></label>
            <label class="field">DL No.<input id="ecDlNo" value="${esc(c.dl_no || "")}"></label>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
            <button class="btn" id="btnEcCancel">Cancel</button>
            <button class="btn btn-primary" id="btnEcSave">Save</button>
          </div>
        `);
        $("btnEcCancel").addEventListener("click", closeModal);
        $("btnEcSave").addEventListener("click", async () => {
          try {
            await api(`/api/catalog/companies/${c.company_id}`, {
              method: "PUT", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: $("ecName").value.trim(), phone: $("ecPhone").value.trim(), address: $("ecAddr").value.trim(), gstin: $("ecGstin").value.trim(), dl_no: $("ecDlNo").value.trim() }),
            });
            toast("Company updated"); closeModal(); await loadMeta();
          } catch (err) { toast(err.message, true); }
        });
      })
    );
    $("catCompaniesBox").querySelectorAll("[data-del-comp]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this company?")) return;
        try { await api(`/api/catalog/companies/${btn.dataset.delComp}`, { method: "DELETE" }); toast("Deleted"); await loadMeta(); }
        catch (err) { toast(err.message, true); }
      })
    );
    $("catCompaniesBox").querySelectorAll("[data-edit-prod]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const p = prods.find((x) => Number(x.product_id) === Number(btn.dataset.editProd));
        if (!p) return;
        openModal(`Edit Product`, `
          <div class="grid grid-2">
            <label class="field span-full">Name *<input id="epName" value="${esc(p.canonical_name)}"></label>
            <label class="field">Company<select id="epComp"><option value="">None</option>${comps.map((c) => `<option value="${c.company_id}" ${Number(c.company_id) === Number(p.company_id) ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></label>
            <label class="field">HSN<input id="epHsn" value="${esc(p.hsn_code || "")}"></label>
            <label class="field">Pack<input id="epPack" value="${esc(p.pack_size || "")}"></label>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
            <button class="btn" id="btnEpCancel">Cancel</button>
            <button class="btn btn-primary" id="btnEpSave">Save</button>
          </div>
        `);
        $("btnEpCancel").addEventListener("click", closeModal);
        $("btnEpSave").addEventListener("click", async () => {
          try {
            await api(`/api/catalog/products/${p.product_id}`, {
              method: "PUT", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                name: $("epName").value.trim(),
                company_id: $("epComp").value ? Number($("epComp").value) : null,
                hsn_code: $("epHsn").value.trim(),
                pack_size: $("epPack").value.trim(),
              }),
            });
            toast("Product updated"); closeModal(); await loadMeta();
          } catch (err) { toast(err.message, true); }
        });
      })
    );
    $("catCompaniesBox").querySelectorAll("[data-del-prod]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this product?")) return;
        try { await api(`/api/catalog/products/${btn.dataset.delProd}`, { method: "DELETE" }); toast("Deleted"); await loadMeta(); }
        catch (err) { toast(err.message, true); }
      })
    );

    // Wire Stockist actions
    $("catStockistsBox").querySelectorAll("[data-edit-stk]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const s = stks.find((x) => Number(x.stockist_id) === Number(btn.dataset.editStk));
        if (!s) return;
        openModal(`Edit Stockist`, `
          <div class="grid grid-2">
            <label class="field span-full">Name *<input id="esName" value="${esc(s.name)}"></label>
            <label class="field">Phone<input id="esPhone" value="${esc(s.phone || "")}"></label>
            <label class="field">Address<input id="esAddr" value="${esc(s.address || "")}"></label>
            <label class="field">GSTIN<input id="esGstin" value="${esc(s.gstin || "")}"></label>
            <label class="field">DL No.<input id="esDlNo" value="${esc(s.dl_no || "")}"></label>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
            <button class="btn" id="btnEsCancel">Cancel</button>
            <button class="btn btn-primary" id="btnEsSave">Save</button>
          </div>
        `);
        $("btnEsCancel").addEventListener("click", closeModal);
        $("btnEsSave").addEventListener("click", async () => {
          try {
            await api(`/api/catalog/stockists/${s.stockist_id}`, {
              method: "PUT", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: $("esName").value.trim(), phone: $("esPhone").value.trim(), address: $("esAddr").value.trim(), gstin: $("esGstin").value.trim(), dl_no: $("esDlNo").value.trim() }),
            });
            toast("Stockist updated"); closeModal(); await loadMeta();
          } catch (err) { toast(err.message, true); }
        });
      })
    );
    $("catStockistsBox").querySelectorAll("[data-del-stk]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this stockist?")) return;
        try { await api(`/api/catalog/stockists/${btn.dataset.delStk}`, { method: "DELETE" }); toast("Deleted"); await loadMeta(); }
        catch (err) { toast(err.message, true); }
      })
    );

    // Wire Party actions
    $("catPartiesBox").querySelectorAll("[data-edit-pty]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const p = ptys.find((x) => Number(x.party_id) === Number(btn.dataset.editPty));
        if (!p) return;
        openModal(`Edit Party`, `
          <div class="grid grid-2">
            <label class="field span-full">Name *<input id="etyName" value="${esc(p.name)}"></label>
            <label class="field">Clinic / Firm / Place<input id="etyClinic" value="${esc(p.clinic_name || "")}"></label>
            <label class="field">Party WhatsApp<input id="etyPhone" value="${esc(p.phone || "")}"></label>
            <label class="field">GSTIN<input id="etyGstin" value="${esc(p.gstin || "")}"></label>
            <label class="field">DL No.<input id="etyDlNo" value="${esc(p.dl_no || "")}"></label>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
            <button class="btn" id="btnEtyCancel">Cancel</button>
            <button class="btn btn-primary" id="btnEtySave">Save</button>
          </div>
        `);
        $("btnEtyCancel").addEventListener("click", closeModal);
        $("btnEtySave").addEventListener("click", async () => {
          try {
            await api(`/api/catalog/parties/${p.party_id}`, {
              method: "PUT", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: $("etyName").value.trim(), clinic_name: $("etyClinic").value.trim(), phone: $("etyPhone").value.trim(), gstin: $("etyGstin").value.trim(), dl_no: $("etyDlNo").value.trim() }),
            });
            toast("Party updated"); closeModal(); await loadMeta();
          } catch (err) { toast(err.message, true); }
        });
      })
    );
    $("catPartiesBox").querySelectorAll("[data-del-pty]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this party?")) return;
        try { await api(`/api/catalog/parties/${btn.dataset.delPty}`, { method: "DELETE" }); toast("Deleted"); await loadMeta(); }
        catch (err) { toast(err.message, true); }
      })
    );
  }

  $("btnAddCompany").addEventListener("click", async () => {
    const name = $("newCompName").value.trim();
    if (!name) return toast("Enter company name.", true);
    try {
      await api("/api/catalog/companies", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, phone: $("newCompPhone").value.trim(), address: $("newCompAddr").value.trim(), gstin: $("newCompGstin").value.trim(), dl_no: $("newCompDlNo").value.trim() }),
      });
      $("newCompName").value = ""; $("newCompPhone").value = ""; $("newCompAddr").value = ""; $("newCompGstin").value = ""; $("newCompDlNo").value = "";
      toast("Company added"); await loadMeta();
    } catch (err) { toast(err.message, true); }
  });
  $("btnAddStockist").addEventListener("click", async () => {
    const name = $("newStkName").value.trim();
    if (!name) return toast("Enter stockist name.", true);
    try {
      await api("/api/catalog/stockists", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, phone: $("newStkPhone").value.trim(), address: $("newStkAddr").value.trim(), gstin: $("newStkGstin").value.trim(), dl_no: $("newStkDlNo").value.trim() }),
      });
      $("newStkName").value = ""; $("newStkPhone").value = ""; $("newStkAddr").value = ""; $("newStkGstin").value = ""; $("newStkDlNo").value = "";
      toast("Stockist added"); await loadMeta();
    } catch (err) { toast(err.message, true); }
  });
  $("btnAddParty").addEventListener("click", async () => {
    const name = $("newPtyName").value.trim();
    if (!name) return toast("Enter party name.", true);
    try {
      await api("/api/catalog/parties", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, clinic_name: $("newPtyClinic").value.trim(), phone: $("newPtyPhone").value.trim(), gstin: $("newPtyGstin").value.trim(), dl_no: $("newPtyDlNo").value.trim() }),
      });
      $("newPtyName").value = ""; $("newPtyClinic").value = ""; $("newPtyPhone").value = ""; $("newPtyGstin").value = ""; $("newPtyDlNo").value = "";
      toast("Party added"); await loadMeta();
    } catch (err) { toast(err.message, true); }
  });

  // ---------- Settings ----------
  $("btnSaveSettings").addEventListener("click", async () => {
    try {
      await api("/api/settings", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ business_name: $("setBizName").value, business_phone: $("setBizPhone").value, business_address: $("setBizAddr").value, business_gstin: $("setBizGstin").value, business_dl_no: $("setBizDlNo").value, payment_footer: $("setFooter").value }),
      });
      toast("Saved");
      loadMeta();
    } catch (err) { toast(err.message, true); }
  });
  $("btnBackupJson").addEventListener("click", () => { flashLoader("Preparing backup..."); window.location = "/api/backup/export"; });

  $("btnSignOut").addEventListener("click", async () => {
    showLoader("Signing out...", true);
    try {
      await fetch("/api/auth/logout", { method: "POST" });
      window.location.reload();
    } catch (err) {
      hideLoader();
      toast(err.message, true);
    }
  });
  $("btnGoogleLogin")?.addEventListener("click", () => showLoader("Opening Google Sign-In...", true));

  async function loadSettingsAndHealth() {
    await loadMeta();
    const h = await api("/api/health");
    if (h.needs_reauth) { $("lockOverlay").classList.add("open"); return; }
    const u = state.auth.user;
    $("accountBox").innerHTML = u
      ? `<div class="grid grid-3">
          <div class="stat-card"><small>Name</small><strong style="font-size:15px">${esc(u.display_name || "-")}</strong></div>
          <div class="stat-card"><small>Email</small><strong class="mono" style="font-size:13px;word-break:break-all">${esc(u.email || u.username || "-")}</strong></div>
          <div class="stat-card"><small>Drive</small><strong style="font-size:15px">${u.drive_mode === "user_drive" ? "Your Google Drive" : "Local"}</strong></div>
        </div>`
      : `<div class="muted">Local mode</div>`;

    const st = h.storage || {};
    renderSyncPill(st);
    $("syncStatusBox").innerHTML = `
      <div class="stats-row" style="margin-bottom:0">
        <div class="stat-card"><small>Status</small><strong>${st.gdrive_connected ? "Connected" : "Local"}</strong></div>
        <div class="stat-card"><small>Pending</small><strong>${(st.pending_events || 0) + (st.pending_files || 0)}</strong></div>
        <div class="stat-card"><small>Snapshot</small><strong>#${st.snapshot_event_seq || 0}</strong></div>
        <div class="stat-card"><small>Last Sync</small><strong style="font-size:13px">${st.last_sync_at ? esc(st.last_sync_at.slice(0, 19).replace("T", " ")) : "—"}</strong>${st.last_error ? `<span class="small" style="color:var(--red)">${esc(st.last_error)}</span>` : ""}</div>
      </div>`;

    const ai = h.ai || {};
    const rows = Object.entries(ai.usage_by_provider || {}).map(([prov, stats]) => `<tr>
      <td data-label="Provider"><strong>${esc(prov)}</strong></td>
      <td data-label="Calls" class="num">${stats.calls}</td>
      <td data-label="OK" class="num">${stats.ok_calls}</td>
      <td data-label="Err" class="num">${stats.error_calls}</td>
      <td data-label="Cost" class="num">$${Number(stats.total_cost_usd || 0).toFixed(4)}</td>
    </tr>`).join("");
    $("aiStatusBox").innerHTML = `
      <div class="grid grid-3" style="margin-bottom:${rows ? "10px" : "0"}">
        <div class="stat-card"><small>Gemini</small><strong>${ai.gemini_configured ? "Ready" : "Missing Key"}</strong></div>
        <div class="stat-card"><small>OpenAI Fallback</small><strong style="color:${ai.openai_fallback_enabled ? "var(--amber)" : "var(--green)"}">${ai.openai_fallback_enabled ? "ON" : "OFF"}</strong></div>
        <div class="stat-card"><small>OpenAI Spend</small><strong>$${Number(ai.openai_spent_usd || 0).toFixed(4)}</strong></div>
      </div>
      ${rows ? `<table class="m-tbl"><thead><tr><th>Provider</th><th class="num">Calls</th><th class="num">OK</th><th class="num">Err</th><th class="num">Cost</th></tr></thead><tbody>${rows}</tbody></table>` : ""}`;
  }

  function renderSyncPill(st) {
    const pill = $("syncPill");
    if (!pill || !st) return;
    const labels = { synced: "Synced", syncing: "Syncing...", pending: `Pending (${(st.pending_events || 0) + (st.pending_files || 0)})`, error: "Sync Error", local_only: "Local" };
    pill.textContent = labels[st.status] || st.status || "Sync";
    pill.className = `sync-pill ${st.status || ""}`;
  }

  async function pollSyncStatus() {
    try { renderSyncPill(await api("/api/sync/status", { silent: true })); } catch { /* ignore */ }
  }

  async function triggerSyncNow() {
    const pill = $("syncPill");
    const orig = pill.textContent;
    pill.textContent = "Syncing...";
    try {
      const res = await api("/api/sync/now?compact=true", { method: "POST" });
      renderSyncPill(res.sync);
      toast("Synced");
      if ($("tab-settings").classList.contains("active")) loadSettingsAndHealth();
    } catch (err) { pill.textContent = orig; toast(err.message, true); }
  }
  $("syncPill").addEventListener("click", triggerSyncNow);
  $("btnSyncNowSettings").addEventListener("click", triggerSyncNow);

  // PWA service worker & install prompt
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => { /* ignore */ });
    });
  }
  let deferredInstallPrompt = null;
  const installBtn = $("btnInstallApp");
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    if (installBtn) installBtn.style.display = "inline-flex";
  });
  installBtn?.addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    try { await deferredInstallPrompt.userChoice; } catch { /* ignore */ }
    deferredInstallPrompt = null;
    installBtn.style.display = "none";
  });
  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    if (installBtn) installBtn.style.display = "none";
    toast("App installed");
  });

  // Boot
  async function bootData() {
    await Promise.all([loadMeta(), loadIntakeHistory(), loadHomeKpis()]);
    if (!document.querySelector("#reviewItemsList .item-card")) openBlankManualForm(false);
    const reqTab = new URLSearchParams(window.location.search).get("tab");
    if (reqTab && reqTab !== "intake" && ["stock", "newbill", "register", "settings", "analytics"].includes(reqTab)) {
      switchTab(reqTab);
    }
    if (!window.__syncPoller) window.__syncPoller = setInterval(pollSyncStatus, 30000);
  }

  (async function boot() {
    showLoader("Loading...", false);
    try {
      const auth = await fetch("/api/auth/status").then((r) => r.json());
      state.auth = auth;
      const oauthErr = new URLSearchParams(window.location.search).get("auth_error");
      if (oauthErr) $("lockErr").textContent = "Sign-in error: " + oauthErr;
      if (auth.auth_required && !auth.authenticated) {
        $("lockOverlay").classList.add("open");
        return;
      }
      await bootData();
    } catch (err) {
      toast("Startup error: " + err.message, true);
    } finally {
      hideLoader();
    }
  })();
})();
