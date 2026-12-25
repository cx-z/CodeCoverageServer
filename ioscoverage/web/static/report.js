    const cycleId = __CYCLE_ID_JSON__;
    const requestedRound = typeof location === "undefined" ? null : new URLSearchParams(location.search).get("round_number");
    let report = null;
    let selectedFileId = null;
    let selectedFile = null;
    let loadingFile = false;
    let requestedFileId = null;
    let refreshTimer = null;
    let administrator = false;
    let refreshing = null;
    let detailRequest = 0;
    let fileSelection = 0;
    let savingLineMark = false;
    document.getElementById('cycle-id').textContent = cycleId;

    function sourceLabel(value, state) {
      const label = ({current_build:'Current Build',historical_inheritance:'Historical Inheritance',mixed:'Current + Historical',none:'No Hit Source'})[value] || value;
      return state === 'covered' || value === 'none' ? label : `${label} (partial regions)`;
    }
    function stateLabel(value) {
      return ({covered:'Covered',uncovered:'Uncovered',not_measurable:'Not Measurable',unknown:'Unknown'})[value] || value;
    }
    function setStatus(state) {
      const status = state.display_status || state.status;
      const dot = document.getElementById('status-dot'); dot.className = `dot ${status}`;
      const diffOnly = report && report.status === 'diff_only';
      document.getElementById('status-text').textContent = status === 'idle' && diffOnly
        ? 'Diff Only' : ({idle:'Idle',queued:'Queued',running:'Analyzing',succeeded:'Completed',failed:'Failed',
          waiting_build:'Waiting for Build',waiting_runs:'Waiting for Test Data',archived:'Archived'})[status] || status;
      if (status === 'archived') {
        document.getElementById('analysis-note').textContent = 'Read-only final MR result';
        document.getElementById('analysis-times').textContent = '';
        return;
      }
      const waiting = ({waiting_build:'Waiting for a Build matching the current commit',
        waiting_runs:'Waiting for test data from the current Build'})[status];
      document.getElementById('analysis-note').textContent = waiting
        ? `${waiting}; ${diffOnly ? 'showing diff only' : 'showing available verified coverage'}`
        : state.error
        ? `Background analysis failed: ${state.error.code}; ${diffOnly ? 'Showing diff only' : 'Showing verified Build evidence'}`
        : ({queued:'Background analysis queued',running:'Background analysis running',failed:diffOnly ? 'Background analysis failed; showing diff only' : 'Background analysis failed; showing verified Build evidence'})[state.status] || '';
      document.getElementById('analysis-times').textContent = [
        ['Requested', state.requested_at], ['Started', state.started_at], ['Completed', state.completed_at]
      ].filter(([, time]) => time).map(([label, time]) => `${label} ${new Date(time).toLocaleString('en-US')}`).join(' · ');
    }
    async function api(path, options={}) {
      const response = await fetch(path, Object.assign({cache:'no-store',credentials:'same-origin'}, options));
      let payload = {};
      try { payload = await response.json(); } catch (_) { payload = {error:'invalid_response'}; }
      if (!response.ok) {
        const message = payload.error === 'reader_maintenance_busy'
          ? 'Server maintenance is temporarily delaying coverage reads. Please try again shortly.'
          : payload.message || payload.error || `HTTP ${response.status}`;
        const error = new Error(message); error.status = response.status; error.code = payload.error; throw error;
      }
      return payload;
    }
    async function readCycleView() {
      // Formal report availability is independent of live GitLab/MR verification.
      let reason;
      try {
        const next = await api(`/api/v1/cycles/${cycleId}/mr-presentation${requestedRound ? "?round_number=" + encodeURIComponent(requestedRound) : ""}`);
        if (next.can_annotate && next.projection) return next;
        reason = ({page_version_unverified:'MR is updating; the latest diff is not yet verified',
          mr_not_open:'MR is closed or merged',
          report_not_available:'MR coverage view is not yet available',
          analysis_pending:'Background analysis is not yet complete',
          analysis_failed:'Background analysis failed'})[next.status] || 'Latest MR coverage view is temporarily unavailable';
      } catch (error) {
        if (error.status === 401 || error.status === 403) throw error;
        // Both MR and formal reads share this barrier; fallback only adds another wait.
        if (error.code === 'reader_maintenance_busy') throw error;
        if (error.code === 'mr_archive_invalid' || error.code === 'report_retired') throw error;
        reason = 'Latest MR is temporarily unavailable';
      }
      const build = await api(`/api/v1/cycles/${cycleId}/report`);
      return {status:'build_report', can_annotate:true, mr:null, analysis:null,
        presentation_id:null, page_version:null, report:build,
        notice:`${reason}; showing the latest successful formal Build report, not the latest MR diff.`,
        projection:{strict_match:true, summary:build.summary, files:build.files}};
    }
    function refresh() {
      clearTimeout(refreshTimer);
      refreshTimer = null;
      // Recovery callers await the same refresh instead of dropping their file request.
      if (refreshing) return refreshing;
      refreshing = refreshReport().finally(() => {
        refreshing = null;
        scheduleRefresh();
      });
      return refreshing;
    }
    function scheduleRefresh() {
      clearTimeout(refreshTimer);
      refreshTimer = null;
      // The in-flight round owns scheduling and reads the latest state on completion.
      if (refreshing) return;
      const delay = report?.lifecycle === 'archived' ? 60000 : document.hidden ? 30000 : 5000;
      refreshTimer = setTimeout(refresh, delay);
    }
    async function refreshReport() {
      try {
        const next = await readCycleView();
        const changed = !report || next.presentation_id !== report.presentation_id ||
          next.report?.orchestration_input_sha256 !== report.report?.orchestration_input_sha256;
        const permissionsChanged = report?.can_manage_mr_line_marks !== next.can_manage_mr_line_marks;
        report = next;
        document.getElementById('content').hidden = false;
        document.getElementById('page-error').hidden = true;
        document.getElementById('report-notice').textContent = next.lifecycle === 'archived'
          ? `${next.notice} Archived ${new Date(next.archived_at).toLocaleString('en-US')}` : next.notice || '';
        for (const archive of next.archives || []) {
          if (archive.archive_id === next.archive_id) continue;
          const link = document.createElement('a');
          link.href = archive.web_url;
          link.textContent = ` Round ${archive.round_number} archive`;
          document.getElementById('report-notice').append(link);
        }
        renderBuildMetadata();
        if (changed) {
          detailRequest++; selectedFileId = null; selectedFile = null; loadingFile = false;
          if (!savingLineMark) requestedFileId = null;
          renderReport(); renderDetail();
        } else if (permissionsChanged) renderDetail();
        setStatus(report.analysis || {status:'succeeded'});
        document.getElementById('retry-analysis').hidden = !administrator || report.lifecycle === 'archived';
        if (administrator && report.lifecycle !== 'archived') await refreshAdminState();
        return report;
      } catch (error) {
        // Maintenance does not change the issued snapshot or supersede a file click.
        if (error.code !== 'reader_maintenance_busy') {
          detailRequest++;
          if (loadingFile) renderDetailError();
        }
        document.getElementById('content').hidden = !report || error.code !== 'reader_maintenance_busy';
        const panel = document.getElementById('page-error'); panel.textContent = error.message; panel.hidden = false;
        return null;
      }
    }
    async function refreshAdminState() {
      try {
        const state = await api(`/api/v1/cycles/${cycleId}/analysis`); setStatus(state);
      } catch (_) { administrator = false; document.getElementById('retry-analysis').hidden = true; }
    }
    function renderReport() {
      const summary = report.projection.summary;
      document.getElementById('covered').textContent = summary.covered;
      document.getElementById('uncovered').textContent = summary.uncovered;
      const partial = document.getElementById('partial-summary');
      partial.hidden = summary.partially_covered == null;
      partial.textContent = partial.hidden ? '' : `Partially Covered: ${summary.partially_covered}`;
      const marked = document.getElementById('marked-summary');
      marked.hidden = summary.marked_unreachable == null;
      marked.textContent = marked.hidden ? '' : `Marked Unreachable: ${summary.marked_unreachable}`;
      document.getElementById('not-measurable').textContent = summary.not_measurable;
      document.getElementById('unknown').textContent = summary.unknown;
      document.getElementById('percent').textContent = summary.changed_line_coverage_percent == null ? '—' : `${summary.changed_line_coverage_percent.toFixed(2)}%`;
      document.getElementById('diff-title').textContent = report.lifecycle === 'archived'
        ? 'Final MR Changed Files and New Lines' : report.mr ? 'Latest MR Changed Files and New Lines' : 'Build Changed Files and New Lines';
      document.getElementById('report-meta').textContent = report.mr
        ? `MR !${report.mr.iid} · Commit ${report.mr.diff.head_sha.slice(0, 8)} · ${report.projection.files.length} changed files${report.report ? ' · Coverage = Covered / (Covered + Uncovered)' : ''}`
        : `${report.projection.files.length} changed files`;
      renderFiles();
    }
    function renderBuildMetadata() {
      // Package availability can change while the immutable diff snapshot stays the same.
      const build = report.report;
      if (report.lifecycle === 'archived') {
        const origin = report.analysis_origin;
        const unavailable = report.input_outcome?.status === 'coverage_unavailable';
        const android = report.platform === 'android' || origin?.coverage_engine === 'jacoco';
        document.querySelector('h1').textContent = android ? 'Android Final MR Coverage' : 'iOS Final MR Coverage';
        document.title = android ? 'Android MR Archive' : 'iOS MR Archive';
        document.getElementById('build-report-meta').textContent = origin
          ? `Final MR archive · Round ${report.round_number} · Source Build ${origin.current_build_id} · Original formal report retired`
          : `Final MR archive · Round ${report.round_number} · ${unavailable ? 'Final coverage could not be verified' : 'No successful coverage report was produced'}`;
        const evidenceTime = report.projection.updated_at;
        document.getElementById('updated-at').textContent = evidenceTime
          ? `Coverage evidence updated ${new Date(evidenceTime).toLocaleString('en-US')}`
          : unavailable ? 'Final coverage evidence could not be verified' : 'No coverage evidence yet';
        return;
      }
      if (!build) {
        document.getElementById('build-report-meta').textContent = report.build_count === 0
          ? 'No Build package or formal Build report yet' : 'No successful formal Build report yet';
        document.getElementById('updated-at').textContent = 'No coverage evidence yet';
        return;
      }
      const android = build.coverage_engine === 'jacoco';
      document.querySelector('h1').textContent = android ? 'Android Changed Line Coverage Report' : 'iOS Changed Line Coverage Report';
      document.title = android ? 'Android Coverage Report' : 'iOS Coverage Report';
      const percent = build.summary.changed_line_coverage_percent;
      // One diff has one displayed ratio, including while an older report awaits reanalysis.
      const sameDiff = report.mr && build.build_diff && ['base_sha', 'start_sha', 'head_sha']
        .every(field => report.mr.diff[field] === build.build_diff[field]);
      const coverage = sameDiff && build.coverage_engine !== 'jacoco' ? '' : ` · Measurable Coverage ${percent == null ? '—' : `${percent.toFixed(2)}%`}`;
      const formalTime = build.updated_at ? ` · Updated ${new Date(build.updated_at).toLocaleString('en-US')}` : '';
      document.getElementById('build-report-meta').textContent = `${build.coverage_engine === 'jacoco' ? `Android / JaCoCo · ${build.variant || 'Unknown variant'} · Green requires all measurable instructions to be hit; partial coverage stays red. Historical coverage uses independent evidence. ` : ''}Formal Build report: Generation ${build.generation} · Build ${build.current_build_id}${build.build_diff ? ` · Commit ${build.build_diff.head_sha.slice(0, 8)}` : ''}${coverage}${formalTime}`;
      const updatedAt = report.mr ? report.projection.updated_at : build.updated_at;
      const timeLabel = report.mr ? 'Coverage evidence updated' : 'Build report updated';
      document.getElementById('updated-at').textContent = updatedAt ? `${timeLabel} ${new Date(updatedAt).toLocaleString('en-US')}` : '—';
    }
    function markedSummary(counts) {
      return `Uncovered: ${counts.uncovered}, including ${counts.marked_unreachable} Marked Unreachable`;
    }
    function renderFiles() {
      const onlyUncovered = document.getElementById('only-uncovered').checked;
      const files = [...report.projection.files, ...(report.report?.build_source_files || [])].filter(file => !onlyUncovered || file.uncovered > 0);
      const list = document.getElementById('file-list'); list.replaceChildren();
      for (const file of files) {
        const button = document.createElement('button'); button.className = `file${file.file_id === selectedFileId ? ' active' : ''}`;
        const path = document.createElement('div'); path.className = 'path'; path.textContent = file.kind === 'build_source' ? `Full Build Source (outside MR) · ${file.source_root_id} · ${file.repo_relative_path}` : file.repo_relative_path;
        const counts = document.createElement('div'); counts.className = 'counts'; counts.textContent = `✓ ${file.covered}  ✕ ${file.uncovered}  Not Measurable ${file.not_measurable || 0}  ? ${file.unknown}`;
        if (file.marked_unreachable != null) {
          counts.textContent = `✓ ${file.covered} · ${markedSummary(file)} · Not Measurable ${file.not_measurable || 0} · ? ${file.unknown}`;
        }
        button.append(path, counts); button.addEventListener('click', () => loadFile(file.file_id)); list.append(button);
      }
      if (!files.length) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = 'No files match the filter'; list.append(empty); }
      if (selectedFile && onlyUncovered && selectedFile.file.uncovered === 0) {
        if (requestedFileId === selectedFileId) requestedFileId = null;
        selectedFileId = null; selectedFile = null; renderDetail();
      }
    }
    async function loadFile(fileId, canRetry = true, selection = ++fileSelection) {
      requestedFileId = fileId;
      const snapshot = report;
      const request = ++detailRequest;
      if (selectedFileId !== fileId || !selectedFile) {
        selectedFileId = fileId; selectedFile = null; loadingFile = true;
        renderFiles(); renderDetail();
      }
      try {
        const buildSource = (snapshot.report?.build_source_files || []).some(file => file.file_id === fileId);
        const path = snapshot.presentation_id && !buildSource
          ? `/api/v1/cycles/${cycleId}/mr-presentation?${new URLSearchParams({page_version:snapshot.page_version, presentation_id:snapshot.presentation_id, file_id:fileId})}`
          : `/api/v1/cycles/${cycleId}/report/files/${fileId}`;
        const next = await api(path);
        if (request !== detailRequest || next.file.file_id !== fileId) return;
        if (!buildSource && snapshot.presentation_id && (next.presentation_id !== snapshot.presentation_id ||
            next.page_version !== snapshot.page_version || next.cycle_id !== cycleId)) return;
        if (buildSource && next.generation !== snapshot.report.generation) { await refresh(); return; }
        loadingFile = false; selectedFile = next; selectedFileId = fileId; renderFiles(); renderDetail();
      } catch (error) {
        if (request !== detailRequest) return;
        if (error.code === 'presentation_expired' && canRetry) {
          const refreshed = await refresh();
          if (selection !== fileSelection || !refreshed ||
              !refreshed.projection.files.some(file => file.file_id === fileId)) return;
          await loadFile(fileId, false, selection);
          return;
        }
        renderDetailError(error.message);
      } finally {
        // A terminal recovery or rejected identity must not leave a loader with
        // no request. Only the current request may finish its selection's state.
        if (request === detailRequest && selection === fileSelection && loadingFile) renderDetailError();
      }
    }
    async function writeLineMark(line) {
      if (savingLineMark || selectedFile?.presentation_id !== report?.presentation_id) return;
      const fileId = selectedFile.file.file_id;
      const payload = {action:line.marked_unreachable ? 'revoke' : 'mark',
        page_version:selectedFile.page_version, presentation_id:selectedFile.presentation_id,
        file_id:fileId, line:line.new_line_number};
      if (line.marked_unreachable) payload.annotation_id = line.marked_unreachable;
      const status = document.getElementById('mark-status');
      status.hidden = false;
      status.textContent = 'Saving annotation…';
      savingLineMark = true;
      renderDetail();
      try {
        await api(`/api/v1/cycles/${cycleId}/mr-line-marks`, {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
        status.textContent = payload.action === 'revoke' ? 'Annotation revoked' : 'Marked as unreachable';
      } catch (error) {
        status.textContent = error.code === 'presentation_expired'
          ? 'The MR view has changed. Review the refreshed lines before trying again.' : error.message;
      } finally {
        // A poll started before the write may still hold the previous presentation.
        if (refreshing) await refreshing;
        const latest = await refresh();
        const selected = latest && [...latest.projection.files, ...(latest.report?.build_source_files || [])]
          .find(file => file.file_id === requestedFileId);
        savingLineMark = false;
        renderDetail();
        if (selected && (!document.getElementById('only-uncovered').checked || selected.uncovered > 0)) {
          await loadFile(selected.file_id, true, fileSelection);
        }
      }
    }
    function renderDetailError(message = 'Code could not be loaded. Select the file again to retry.') {
      loadingFile = false;
      const detail = document.getElementById('detail'); detail.replaceChildren();
      const empty = document.createElement('div'); empty.className = 'empty error'; empty.textContent = message; detail.append(empty);
    }
    function renderDetail() {
      const detail = document.getElementById('detail'); detail.replaceChildren();
      if (loadingFile) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = 'Loading code…'; detail.append(empty); return; }
      if (!selectedFile) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = 'Select a file to view changed lines'; detail.append(empty); return; }
      const onlyUncovered = document.getElementById('only-uncovered').checked;
      const lines = selectedFile.lines.filter(line => !onlyUncovered || line.state === 'uncovered');
      if (!lines.length) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = 'No changed lines in this file match the filter'; detail.append(empty); return; }
      for (const line of lines) {
        const row = document.createElement('div'); row.className = 'line-row';
        const number = document.createElement('div'); number.className = 'line-number'; number.textContent = line.new_line_number;
        const state = document.createElement('span');
        state.className = `badge badge-${line.marked_unreachable ? 'marked-unreachable' : line.state}`;
        state.textContent = line.marked_unreachable ? 'Marked Unreachable'
          : line.partially_covered ? 'Partially Covered' : stateLabel(line.state);
        if (line.marked_unreachable) state.title = 'Marked Unreachable';
        const source = document.createElement('span'); source.className = 'badge source-badge'; source.textContent = sourceLabel(line.coverage_source || (line.instruction_evidence?.historical_evidence ? 'historical_inheritance' : line.state === 'covered' ? 'current_build' : 'none'), line.state);
        if (line.evidence) source.title = `Source Build ${line.evidence.build_id} · ${line.evidence.git_sha || ''}`;
        if (line.instruction_evidence?.historical_evidence) source.title = line.instruction_evidence.historical_evidence.map(item => `Build ${item.build_id} · ${item.git_sha} · ${item.proof}`).join('\n');
        const code = document.createElement('div'); code.className = 'source'; code.textContent = line.source_text || '';
        row.append(number, state, source, code);
        if (report.can_manage_mr_line_marks && (line.can_mark_unreachable || line.marked_unreachable)) {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'mark-action';
          button.textContent = line.marked_unreachable ? 'Revoke Annotation' : 'Mark Unreachable';
          button.disabled = savingLineMark;
          button.addEventListener('click', () => writeLineMark(line));
          row.append(button);
        }
        detail.append(row);
      }
    }
    document.getElementById('only-uncovered').addEventListener('change', () => { renderFiles(); renderDetail(); });
    document.getElementById('retry-analysis').addEventListener('click', async () => { try { await api(`/api/v1/cycles/${cycleId}/analysis/retry`, {method:'POST'}); await refreshAdminState(); } catch (error) { const panel = document.getElementById('page-error'); panel.textContent = error.message; panel.hidden = false; } });
    api('/api/v1/auth/session').then(payload => { administrator = payload.user.role === 'admin'; document.getElementById('retry-analysis').hidden = !administrator; }).catch(() => {}).finally(() => {
      // Visibility must not bypass Session initialization or create an early timer.
      document.addEventListener('visibilitychange', () => {
        if (document.hidden) scheduleRefresh();
        else refresh();
      });
      return refresh();
    });
