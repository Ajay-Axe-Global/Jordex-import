
    let shipments = [];
    let activeFolder = null;
    let activeFile = null;

    function esc(t) { if (!t) return ""; const d = document.createElement('div'); d.textContent = t; return d.innerHTML; }

    async function loadShipments() {
      try {
        const r = await fetch('/api/shipments');
        const d = await r.json();
        if (!d.ok) return;
        shipments = d.shipments;
        renderFolders();
      } catch (e) { console.error(e); }
    }

    function renderFolders() {
      const list = document.getElementById('folderList');
      if (!shipments.length) {
        list.innerHTML = '<div class="empty-state"><span class="material-icons-outlined">inventory_2</span><p>No shipments found</p></div>';
        return;
      }

      // Sort: queue items first, then by folder name descending (OI numbers are sequential)
      const sorted = [...shipments].sort((a, b) => {
        // Check if either has a Comparison_Result.json (scraped)
        const aHasComp = a.files.some(f => f.name === 'Comparison_Result.json' || (f.path && f.path.includes('Comparison_Result')));
        const bHasComp = b.files.some(f => f.name === 'Comparison_Result.json' || (f.path && f.path.includes('Comparison_Result')));
        // Scraped items first
        if (aHasComp && !bHasComp) return -1;
        if (!aHasComp && bHasComp) return 1;
        // Then sort by folder name descending (higher OI number = newer)
        return b.folder.localeCompare(a.folder);
      });

      list.innerHTML = sorted.map(s => {
        const isActive = activeFolder === s.folder;
        let badges = '';
        if (s.has_hbl) badges += '<span class="badge badge-hbl">HBL</span>';
        if (s.has_mbl) badges += '<span class="badge badge-mbl">MBL</span>';
        if (s.has_tracking) badges += '<span class="badge" style="background:#fdf2f8; color:#db2777; border-color:#fbcfe8;">TRK</span>';
        const hasComp = s.files.some(f => f.name === 'Comparison_Result.json' || (f.path && f.path.includes('Comparison_Result')));
        if (hasComp) badges += '<span class="badge" style="background:#eef2ff; color:#4f46e5; border-color:#c7d2fe;">CMP</span>';

        let filesHtml = '';
        if (isActive) {
          filesHtml = '<div class="nested-list">' + s.files.filter(f => f.type === 'pdf').map(f => `
          <div class="nested-item ${activeFile === f.name ? 'active' : ''}" onclick="event.stopPropagation(); selectFile('${esc(s.folder)}','${esc(f.name)}','${esc(f.path)}')">
            <span class="material-icons-outlined" style="font-size:14px">picture_as_pdf</span>
            <span class="truncate">${esc(f.name)}</span>
          </div>
        `).join('') + '</div>';
        }

        return `
        <div class="fold ${isActive ? 'active' : ''}" onclick="selectFolder('${esc(s.folder)}')">
          <div class="fold-name">
            <span>${esc(s.folder)}</span>
            <div style="display:flex; gap:4px">${badges}</div>
          </div>
          <div class="fold-meta" style="display:flex; justify-content:space-between; margin-top:2px; font-size:10px;">
            <span style="color:var(--text-muted); font-weight:600;">${esc(s.date || '')}</span>
            <span>${s.pdf_count} PDFs &middot; ${s.json_count} Data</span>
          </div>
          ${filesHtml}
        </div>
      `;
      }).join('');
    }

    function selectFolder(folder) {
      activeFolder = folder;
      activeFile = null;
      renderFolders();

      const ship = shipments.find(s => s.folder === folder);
      const area = document.getElementById('contentArea');
      const pdfFiles = ship ? ship.files.filter(f => f.type === 'pdf') : [];
      const hasComparison = ship && ship.files.some(f => f.name === 'Comparison_Result.json' || (f.path && f.path.includes('Comparison_Result')));

      if (hasComparison) {
        area.innerHTML = `
        <div class="toolbar">
          <span class="toolbar-title">${esc(folder)} - Import Comparison</span>
        </div>
        <div class="viewer" id="viewerArea" style="overflow-y:auto; padding:20px; background:var(--white);">
          <div id="comparisonView"><div class="empty-state"><p>Loading comparison data...</p></div></div>
        </div>`;
        
        fetch(`/api/import/comparison/${folder}`)
          .then(r => r.json())
          .then(d => {
             if(d.ok) {
                 renderImportComparison(d, folder);
             } else {
                 document.getElementById('comparisonView').innerHTML = '<div class="empty-state"><p>Error loading comparison</p></div>';
             }
          }).catch(e => {
             console.error(e);
             document.getElementById('comparisonView').innerHTML = '<div class="empty-state"><p>Error loading comparison</p></div>';
          });
      } else {
        area.innerHTML = `
        <div class="toolbar">
          <span class="toolbar-title">${esc(folder)}</span>
        </div>
        <div class="viewer" id="viewerArea">
          <div class="empty-state">
            <span class="material-icons-outlined">touch_app</span>
            <p>Select a document to begin</p>
          </div>
        </div>`;
        
        if (pdfFiles.length && !activeFile) {
          selectFile(folder, pdfFiles[0].name, pdfFiles[0].path);
        }
      }
    }

    async function selectFile(folder, filename, filePath) {
      activeFile = filename;
      renderFolders();

      const viewer = document.getElementById('viewerArea');
      const ship = shipments.find(s => s.folder === folder);
      const stem = filename.replace(/\.pdf$/i, '').toUpperCase();
      let jsonFile = null;
      let trackingImg = null;
      let trackingJson = null;
      let hasComparison = false;

      if (ship) {
        const exactName = filename.replace(/\.pdf$/i, '.json');
        jsonFile = ship.files.find(f => f.name.toLowerCase() === exactName.toLowerCase());
        if (!jsonFile) {
          if (stem.includes('HBL')) jsonFile = ship.files.find(f => f.name.toUpperCase() === 'HBL.JSON');
          else if (stem.includes('MBL')) jsonFile = ship.files.find(f => f.name.toUpperCase() === 'MBL.JSON');
        }
        trackingImg = ship.files.find(f => f.type === 'tracking_img');
        trackingJson = ship.files.find(f => f.type === 'tracking_json');
        hasComparison = ship.files.some(f =>
          f.name === 'Comparison_Result.json' ||
          (f.path && f.path.includes('Comparison_Result'))
        );
      }

      viewer.innerHTML = `
      <div class="v-left">
        <div class="panel-head">
          <span>PDF Preview</span>
          <a href="/api/shipments/${filePath}" target="_blank" class="btn-sm">
            <span class="material-icons-outlined" style="font-size:14px">open_in_new</span> Open
          </a>
        </div>
        <div style="flex:1">
          <iframe src="/api/shipments/${filePath}#toolbar=0" style="width:100%; height:100%; border:none"></iframe>
        </div>
      </div>
      <div class="v-right">
        <div class="panel-head" style="margin:-20px -20px 20px -20px">
          <div style="display:flex; gap:16px">
            <span id="tabExtract" onclick="showTab('extract')" style="cursor:pointer; color:var(--accent); border-bottom:2px solid var(--accent); padding-bottom:10px">Extracted Data</span>
            ${trackingImg || trackingJson ? `<span id="tabTracking" onclick="showTab('tracking')" style="cursor:pointer; color:var(--text-sec); padding-bottom:10px">Carrier Tracking</span>` : ''}
            ${hasComparison ? `<span id="tabImport" onclick="showTab('import')" style="cursor:pointer; color:var(--text-sec); padding-bottom:10px">Import Comparison</span>` : ''}
          </div>
        </div>
        
        <div id="extractView">
          <div id="jsonView"><div class="empty-state"><p>Loading...</p></div></div>
        </div>

        <div id="trackingView" style="display:none">
          ${trackingImg ? `<div class="sec-title"><span>Carrier Screenshot</span></div><div class="card" style="padding:0; overflow:hidden"><img src="/api/shipments/${trackingImg.path}" style="width:100%; display:block; cursor:zoom-in" onclick="window.open(this.src)"></div>` : ''}
          <div id="trackingDataView"><div class="empty-state"><p>Loading tracking data...</p></div></div>
        </div>

        <div id="importView" style="display:none">
          <div id="comparisonView"><div class="empty-state"><p>Loading comparison...</p></div></div>
        </div>
      </div>`;

      window.showTab = (tab) => {
        const tabs = { extract: 'extractView', tracking: 'trackingView', import: 'importView' };
        const tabEls = { extract: 'tabExtract', tracking: 'tabTracking', import: 'tabImport' };
        for (const [k, v] of Object.entries(tabs)) {
          const el = document.getElementById(v);
          const tel = document.getElementById(tabEls[k]);
          if (el) el.style.display = k === tab ? 'block' : 'none';
          if (tel) {
            tel.style.color = k === tab ? 'var(--accent)' : 'var(--text-sec)';
            tel.style.borderBottom = k === tab ? '2px solid var(--accent)' : 'none';
          }
        }
      };

      if (jsonFile) {
        try {
          const r = await fetch(`/api/shipments/${jsonFile.path}`);
          const d = await r.json();
          if (d.ok) renderJson(d.data);
        } catch (e) { console.error(e); }
      } else {
        document.getElementById('jsonView').innerHTML = '<div class="empty-state"><p>No extraction data</p></div>';
      }

      if (trackingJson) {
        try {
          const r = await fetch(`/api/shipments/${trackingJson.path}`);
          const d = await r.json();
          if (d.ok) renderTracking(d.data);
        } catch (e) { console.error(e); }
      }

      if (hasComparison) {
        try {
          const r = await fetch(`/api/import/comparison/${folder}`);
          const d = await r.json();
          if (d.ok) renderImportComparison(d, folder);
        } catch (e) { console.error(e); }
      }
    }


    function renderJson(data) {
      const el = document.getElementById('jsonView');
      let html = '';

      // â”€â”€ Document Type + BL Type badges â”€â”€
      const docType = (data.document_type || '').toUpperCase();
      const blType = (data.bl_type || '').toUpperCase();
      const isMBL = docType.includes('MASTER');
      const isWaybill = blType.includes('WAYBILL');

      html += `<div style="display:flex; gap:8px; margin-bottom:16px; flex-wrap:wrap">`;
      html += `<span class="type-badge ${isMBL ? 'mbl' : 'hbl'}">${esc(docType)}</span>`;
      if (blType) {
        html += `<span class="type-badge ${isWaybill ? 'waybill' : 'original'}">${esc(blType)}</span>`;
      }
      if (data.is_direct) {
        html += `<span class="type-badge mbl" style="background:var(--emerald-light);color:var(--emerald);border-color:#a7f3d0">DIRECT FILE</span>`;
      }
      html += `</div>`;

      // â”€â”€ Reference Number â”€â”€
      if (data.reference_number) {
        html += `
        <div class="field-row">
          <span class="field-label">Reference No.</span>
          <span class="field-val highlight">${esc(data.reference_number)}</span>
        </div>`;
      }

      // â”€â”€ Core parties â”€â”€
      const partyKeys = ['shipper', 'consignee', 'notify', 'carrier_name'];
      html += `<div class="sec-title"><span>Parties</span></div>`;
      partyKeys.forEach(key => {
        const val = data[key];
        if (val !== undefined) {
          const isNull = !val;
          html += `
          <div class="field-row">
            <span class="field-label">${key.replace(/_/g, ' ')}</span>
            <span class="field-val ${isNull ? 'null' : ''}">${esc(String(val || 'null'))}</span>
          </div>`;
        }
      });

      // â”€â”€ Voyage / Route â”€â”€
      const routeKeys = ['vessel', 'voyage', 'port_of_loading', 'port_of_discharge', 'place_of_delivery'];
      html += `<div class="sec-title"><span>Route</span></div>`;
      html += `<div class="card"><div class="card-body">`;
      routeKeys.forEach(key => {
        const val = data[key];
        if (val !== undefined) {
          const isNull = !val;
          html += `
          <div class="field-row">
            <span class="field-label">${key.replace(/_/g, ' ')}</span>
            <span class="field-val ${isNull ? 'null' : ''}">${esc(String(val || 'null'))}</span>
          </div>`;
        }
      });
      html += `</div></div>`;

      // â”€â”€ Cargo summary â”€â”€
      const cargoKeys = ['marks_and_numbers', 'number_and_type_of_packages', 'description',
        'total_gross_weight', 'total_measurement', 'shipped_on_board_date',
        'freight_charges', 'issue_place_and_date'];
      html += `<div class="sec-title"><span>Cargo Details</span></div>`;
      html += `<div class="card"><div class="card-body">`;
      cargoKeys.forEach(key => {
        const val = data[key];
        if (val !== undefined) {
          const isNull = !val;
          html += `
          <div class="field-row">
            <span class="field-label">${key.replace(/_/g, ' ')}</span>
            <span class="field-val ${isNull ? 'null' : ''}">${esc(String(val || 'null'))}</span>
          </div>`;
        }
      });
      html += `</div></div>`;

      // â”€â”€ Containers â”€â”€
      if (data.containers && data.containers.length) {
        html += `<div class="sec-title"><span>Containers (${data.containers.length})</span></div>`;
        data.containers.forEach((c, i) => {
          const hasRawWarning = c.container_no_raw && c.container_no_raw !== c.container_no;
          html += `
          <div class="card container-card">
            <div class="card-head">
              <span style="font-family:'IBM Plex Mono', monospace; font-size:12px; font-weight:700">${esc(c.container_no || 'Container ' + (i + 1))}</span>
              <div style="display:flex; gap:4px; align-items:center">
                ${c.container_type ? `<span class="badge" style="background:var(--indigo-light);color:var(--indigo);border:1px solid #c7d2fe; padding: 4px 10px">${esc(c.container_type)}</span>` : ''}
              </div>
            </div>
            <div class="card-body">
              ${hasRawWarning ? `<div style="padding:4px 8px;background:#fffbeb;border:1px solid #fef3c7;border-radius:6px;font-size:10px;color:#92400e;margin-bottom:8px">Original value: ${esc(c.container_no_raw)} (auto-corrected)</div>` : ''}
              <div style="display:grid; grid-template-columns: 1fr 1fr; gap:16px;">
                <div class="field-row" style="border:none; padding:4px 0">
                  <span class="field-label" style="width:45%">Package Qty</span>
                  <span class="field-val" style="font-weight:700">${esc(String(c.package_qty || '--'))}</span>
                </div>
                <div class="field-row" style="border:none; padding:4px 0">
                  <span class="field-label" style="width:45%">Package Type</span>
                  <span class="field-val">${esc(String(c.package_type || '--'))}</span>
                </div>
                <div class="field-row" style="border:none; padding:4px 0">
                  <span class="field-label" style="width:45%">Gross Weight</span>
                  <span class="field-val">${esc(String(c.gross_weight || '--'))}</span>
                </div>
                <div class="field-row" style="border:none; padding:4px 0">
                  <span class="field-label" style="width:45%">Measurement</span>
                  <span class="field-val">${esc(String(c.measurement || '--'))}</span>
                </div>
              </div>
              ${c.goods_description ? `
                <div style="margin-top:12px; padding-top:12px; border-top:1px solid #f1f5f9">
                  <span class="field-label" style="display:block; margin-bottom:4px">Container Goods</span>
                  <span class="field-val" style="font-size:11px; color:var(--text-sec); line-height:1.4">${esc(c.goods_description)}</span>
                </div>
              ` : ''}
            </div>
          </div>`;
        });
      }

      el.innerHTML = html;
    }

    function renderTracking(data) {
      const el = document.getElementById('trackingDataView');
      if (!el) return;
      let html = '';

      // â”€â”€ Status Banner â”€â”€
      const status = (data.status || 'Unknown').toUpperCase();
      let statusColor = 'var(--text-sec)';
      let statusBg = '#f1f5f9';

      if (status.includes('DELIVERED') || status.includes('ARRIVED')) {
        statusColor = 'var(--emerald)'; statusBg = 'var(--emerald-light)';
      } else if (status.includes('TRANSIT') || status.includes('DEPARTED')) {
        statusColor = 'var(--indigo)'; statusBg = 'var(--indigo-light)';
      }

      html += `
      <div style="padding:16px; background:${statusBg}; color:${statusColor}; border-radius:12px; margin-top:20px; text-align:center;">
          <div style="font-size:10px; font-weight:800; letter-spacing:0.1em; margin-bottom:4px">CURRENT STATUS</div>
          <div style="font-size:18px; font-weight:800; font-family:'IBM Plex Mono', monospace">${esc(status)}</div>
      </div>`;

      // â”€â”€ Core Details â”€â”€
      html += `<div class="sec-title"><span>Shipment Details</span></div>`;
      html += `<div class="card"><div class="card-body">`;
      const keys = ['carrier', 'vessel', 'voyage', 'pol', 'pod', 'eta_pod', 'total_containers'];
      keys.forEach(key => {
        const val = data[key];
        if (val) {
          html += `
              <div class="field-row">
                <span class="field-label">${key.toUpperCase()}</span>
                <span class="field-val">${esc(String(val))}</span>
              </div>`;
        }
      });
      html += `</div></div>`;

      // â”€â”€ Events / Timeline â”€â”€
      if (data.events && data.events.length) {
        html += `<div class="sec-title"><span>Tracking Events</span></div>`;
        html += `<div style="display:flex; flex-direction:column; gap:8px">`;
        data.events.forEach(ev => {
          html += `
              <div class="card" style="margin-bottom:8px">
                  <div class="card-body" style="padding:12px">
                      <div style="display:flex; justify-content:space-between; margin-bottom:4px">
                          <span style="font-size:10px; font-weight:700; color:var(--text-muted)">${esc(ev.date || ev.timestamp || '')}</span>
                          <span style="font-size:10px; font-weight:800; color:var(--accent)">${esc(ev.location || '')}</span>
                      </div>
                      <div style="font-size:12px; font-weight:600; color:var(--text-main)">${esc(ev.description || ev.event || '')}</div>
                  </div>
              </div>`;
        });
        html += `</div>`;
      }

      el.innerHTML = html;
    }


    function renderImportComparison(comp, folder) {
      const el = document.getElementById('comparisonView');
      let h = '';

      h += `<div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:16px; padding:0 8px">
        <div style="font-size:14px; font-weight:700">${esc(folder)} â€” Import Comparison</div>
        <div style="display:flex; gap:8px">
          <button class="btn-sm" onclick="addAllToQueue('${esc(folder)}')" style="background:var(--accent); color:#fff; border-color:var(--accent)">
            <span class="material-icons-outlined" style="font-size:14px">add</span> Add to Queue
          </button>
          <button class="btn-sm" onclick="updateImport('${esc(folder)}')" style="background:#059669; color:#fff; border-color:#059669">
            <span class="material-icons-outlined" style="font-size:14px">sync</span> Update Now
          </button>
        </div>
      </div>`;

      function buildSection(title, icon, items, tab) {
        let mm = 0;
        items.forEach(i => { if (i.status === 'MISMATCH' || i.status === 'ADDED' || i.status === 'UPDATED') mm++; });
        const bc = mm > 0 ? '#fef2f2' : '#ecfdf5';
        const tc = mm > 0 ? '#dc2626' : '#16a34a';
        const bt = mm > 0 ? mm + ' mismatch' : 'All match';

        let s = `<div style="border:1px solid var(--border); border-radius:8px; margin-bottom:12px; overflow:hidden">
          <div style="padding:8px 12px; background:#f8fafc; border-bottom:1px solid var(--border); display:flex; align-items:center; gap:6px">
            <span class="material-icons-outlined" style="font-size:14px; color:var(--accent)">${icon}</span>
            <span style="font-size:11px; font-weight:700; text-transform:uppercase; letter-spacing:.5px; color:#64748b">${title}</span>
            <span style="margin-left:auto; font-size:9px; font-weight:700; padding:2px 8px; border-radius:10px; background:${bc}; color:${tc}">${bt}</span>
          </div>
          <table style="width:100%; border-collapse:collapse; font-size:11px">
            <thead><tr style="background:#fafbfd">
              <th style="width:28px; padding:6px; text-align:center"><input type="checkbox" onchange="togAllImport(this,'${tab}')"></th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8; text-transform:uppercase">Field</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8; text-transform:uppercase">Jordex</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8; text-transform:uppercase">Document</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8; text-transform:uppercase">Status</th>
            </tr></thead><tbody>`;

        function formatVal(val, isParty) {
          if (!val) return '—';
          let str = esc(val);
          if (isParty) {
            str = str.replace(/\n/g, '<br>');
            if (str.includes('(from Address Book)')) {
               str = str.replace('(from Address Book)', '<br><span style="color:#94a3b8; font-style:italic; font-size:9px">(from Address Book)</span>');
            }
          }
          return str;
        }

        items.forEach(i => {
          const chk = i.status !== 'MATCH';
          const statusColors = { MATCH: '#ecfdf5;color:#16a34a', MISMATCH: '#fef2f2;color:#dc2626', ADDED: '#eff4ff;color:#2563eb', UPDATED: '#fffbeb;color:#d97706' };
          const sc = statusColors[i.status] || statusColors.MATCH;
          const isParty = title === 'Parties';
          s += `<tr style="border-bottom:1px solid #f1f5f9">
            <td style="padding:6px; text-align:center; vertical-align:top"><input type="checkbox" class="imp-cb" data-tab="${tab}" data-field="${esc(i.field)}" data-value="${esc(i.document_value || '')}" ${chk ? 'checked' : ''}></td>
            <td style="padding:6px; font-weight:600; color:#6b7084; font-size:10px; vertical-align:top">${esc(i.field)}</td>
            <td style="padding:6px; font-family:'IBM Plex Mono',monospace; font-size:10px; vertical-align:top; line-height:1.4">${formatVal(i.jordex_value, isParty)}</td>
            <td style="padding:6px; font-family:'IBM Plex Mono',monospace; font-size:10px; vertical-align:top; line-height:1.4">${formatVal(i.document_value, isParty)}</td>
            <td style="padding:6px; vertical-align:top"><span style="font-size:9px; font-weight:700; padding:2px 7px; border-radius:10px; background:${sc}">${i.status}</span></td>
          </tr>`;
        });
        return s + '</tbody></table></div>';
      }

      function buildContSection(title, icon, containers, tab) {
        let mm = 0;
        containers.forEach(c => (c.fields || []).forEach(f => { if (f.status !== 'MATCH') mm++; }));
        const bc = mm > 0 ? '#fef2f2' : '#ecfdf5';
        const tc = mm > 0 ? '#dc2626' : '#16a34a';
        const bt = mm > 0 ? mm + ' mismatch' : 'All match';

        let s = `<div style="border:1px solid var(--border); border-radius:8px; margin-bottom:12px; overflow:hidden">
          <div style="padding:8px 12px; background:#f8fafc; border-bottom:1px solid var(--border); display:flex; align-items:center; gap:6px">
            <span class="material-icons-outlined" style="font-size:14px; color:var(--accent)">${icon}</span>
            <span style="font-size:11px; font-weight:700; text-transform:uppercase; letter-spacing:.5px; color:#64748b">${title}</span>
            <span style="margin-left:auto; font-size:9px; font-weight:700; padding:2px 8px; border-radius:10px; background:${bc}; color:${tc}">${bt}</span>
          </div>
          <table style="width:100%; border-collapse:collapse; font-size:11px">
            <thead><tr style="background:#fafbfd">
              <th style="width:28px; padding:6px; text-align:center"><input type="checkbox" onchange="togAllImport(this,'${tab}')"></th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8">Field</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8">Jordex</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8">Document</th>
              <th style="padding:6px; text-align:left; font-size:10px; color:#94a3b8">Status</th>
            </tr></thead><tbody>`;

        containers.forEach(c => {
          const cno = c.container || 'Container';
          s += `<tr><td colspan="5" style="padding:5px 10px; background:#eff4ff; font-weight:700; color:#4f46e5; font-size:11px">
            <span class="material-icons-outlined" style="font-size:13px; vertical-align:middle; margin-right:3px">inventory_2</span>${esc(cno)}</td></tr>`;
          (c.fields || []).forEach(f => {
            const chk = f.status !== 'MATCH';
            const statusColors = { MATCH: '#ecfdf5;color:#16a34a', MISMATCH: '#fef2f2;color:#dc2626', ADDED: '#eff4ff;color:#2563eb', UPDATED: '#fffbeb;color:#d97706' };
            const sc = statusColors[f.status] || statusColors.MATCH;
            s += `<tr style="border-bottom:1px solid #f1f5f9">
              <td style="padding:6px; text-align:center"><input type="checkbox" class="imp-cb" data-tab="${tab}" data-container="${esc(cno)}" data-field="${esc(f.field)}" data-value="${esc(f.document_value || '')}" ${chk ? 'checked' : ''}></td>
              <td style="padding:6px; font-weight:600; color:#6b7084; font-size:10px">${esc(f.field)}</td>
              <td style="padding:6px; font-family:'IBM Plex Mono',monospace; font-size:10px">${esc(f.jordex_value || 'â€”')}</td>
              <td style="padding:6px; font-family:'IBM Plex Mono',monospace; font-size:10px">${esc(f.document_value || 'â€”')}</td>
              <td style="padding:6px"><span style="font-size:9px; font-weight:700; padding:2px 7px; border-radius:10px; background:${sc}">${f.status}</span></td>
            </tr>`;
          });
        });
        return s + '</tbody></table></div>';
      }

      h += buildSection('Parties', 'group', comp.Parties || [], 'Parties');
      h += buildSection('Carrier', 'local_shipping', comp.Carrier || [], 'Carrier');
      h += buildContSection('Cargo', 'inventory_2', comp.Cargo || [], 'Cargo');
      if (comp.Compliance && comp.Compliance.length) {
        h += buildSection('Compliance', 'verified_user', comp.Compliance, 'Compliance');
      }

      el.innerHTML = h;
    }

    function togAllImport(master, tab) {
      document.querySelectorAll(`.imp-cb[data-tab="${tab}"]`).forEach(cb => cb.checked = master.checked);
    }

    function collectCheckedFields() {
      const fields = {};
      document.querySelectorAll('.imp-cb:checked').forEach(cb => {
        const tab = cb.dataset.tab;
        const field = cb.dataset.field;
        const value = cb.dataset.value;
        const container = cb.dataset.container || '';
        if (!value || value === '(empty)') return;
        if (tab === 'Cargo' && container) {
          if (!fields[tab]) fields[tab] = {};
          if (!fields[tab][container]) fields[tab][container] = {};
          fields[tab][container][field] = value;
        } else {
          if (!fields[tab]) fields[tab] = {};
          fields[tab][field] = value;
        }
      });
      return fields;
    }

    async function addAllToQueue(folder) {
      const fields = collectCheckedFields();
      try {
        await fetch('/api/import/queue-add', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ items: [{ folder, fields }] })
        });
        alert('Added to update queue. Go to Dashboard to run all updates.');
      } catch (e) { alert('Error: ' + e.message); }
    }

    async function updateImport(folder) {
      const fields = collectCheckedFields();
      if (!Object.keys(fields).length) { alert('No fields selected'); return; }
      try {
        await fetch(`/api/import/update/${folder}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ fields })
        });
        alert('Update started. Check logs for progress.');
      } catch (e) { alert('Error: ' + e.message); }
    }

    async function scrapeAll() {
      if (!confirm('This will login to Jordex and scrape all pending queue items. Continue?')) return;
      try {
        const r = await fetch('/api/import/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ approve_mode: 'auto' })
        });
        const d = await r.json();
        alert(d.ok ? 'Scrape started. Check Import dashboard for progress.' : (d.message || 'Failed'));
      } catch (e) { alert('Error: ' + e.message); }
    }

    async function runUpdates() {
      if (!confirm('This will run all queued field updates in Jordex. Continue?')) return;
      try {
        const r = await fetch('/api/import/run-updates', { method: 'POST' });
        const d = await r.json();
        if (d.ok) {
          alert(`Running ${d.count} update(s). Check Import dashboard for progress.`);
        } else {
          alert(d.message || 'No items to update');
        }
      } catch (e) { alert('Error: ' + e.message); }
    }

    loadShipments();
    window.addEventListener('message', (e) => {
      if (e.data?.action === 'refreshShipments') loadShipments();
    });
  
