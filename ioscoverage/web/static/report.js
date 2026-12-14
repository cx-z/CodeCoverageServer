    const cycleId = __CYCLE_ID_JSON__;
    let report = null;
    let selectedFileId = null;
    let selectedFile = null;
    let requestedFileId = null;
    let refreshTimer = null;
    let administrator = false;
    let refreshing = null;
    let detailRequest = 0;
    let fileSelection = 0;
    let savingLineMark = false;
    document.getElementById('cycle-id').textContent = cycleId;

    function sourceLabel(value, state) {
      const label = ({current_build:'当前 Build',historical_inheritance:'历史继承',mixed:'当前 + 历史',none:'无命中来源'})[value] || value;
      return state === 'covered' || value === 'none' ? label : `${label}（部分 region）`;
    }
    function stateLabel(value) {
      return ({covered:'Covered',uncovered:'Uncovered',not_measurable:'不可测量',unknown:'Unknown'})[value] || value;
    }
    function setStatus(state) {
      const dot = document.getElementById('status-dot'); dot.className = `dot ${state.status}`;
      const diffOnly = report && report.status === 'diff_only';
      document.getElementById('status-text').textContent = state.status === 'idle' && diffOnly
        ? '仅展示 diff' : ({idle:'空闲',queued:'排队中',running:'分析中',succeeded:'已完成',failed:'失败'})[state.status] || state.status;
      document.getElementById('analysis-note').textContent = state.error
        ? `后台分析失败：${state.error.code}；${diffOnly ? '当前仅展示 diff' : '当前展示仍使用已验证的构建证据'}`
        : ({queued:'后台分析排队中',running:'后台分析中',failed:diffOnly ? '后台分析失败；当前仅展示 diff' : '后台分析失败；当前展示使用已验证的构建证据'})[state.status] || '';
      document.getElementById('analysis-times').textContent = [
        ['请求', state.requested_at], ['开始', state.started_at], ['完成', state.completed_at]
      ].filter(([, time]) => time).map(([label, time]) => `${label} ${new Date(time).toLocaleString()}`).join(' · ');
    }
    async function api(path, options={}) {
      const response = await fetch(path, Object.assign({cache:'no-store',credentials:'same-origin'}, options));
      let payload = {};
      try { payload = await response.json(); } catch (_) { payload = {error:'invalid_response'}; }
      if (!response.ok) { const error = new Error(payload.message || payload.error || `HTTP ${response.status}`); error.status = response.status; error.code = payload.error; throw error; }
      return payload;
    }
    async function readCycleView() {
      // Formal report availability is independent of live GitLab/MR verification.
      let reason;
      try {
        const next = await api(`/api/v1/cycles/${cycleId}/mr-presentation`);
        if (next.can_annotate && next.projection) return next;
        reason = ({page_version_unverified:'MR 正在更新，尚未确认最新 diff',
          mr_not_open:'MR 已关闭或已合并',
          report_not_available:'MR 覆盖投影尚不可用',
          analysis_pending:'后台分析尚未完成',
          analysis_failed:'后台分析失败'})[next.status] || '最新 MR 投影暂不可用';
      } catch (error) {
        if (error.status === 401 || error.status === 403) throw error;
        reason = '最新 MR 暂不可用';
      }
      const build = await api(`/api/v1/cycles/${cycleId}/report`);
      return {status:'build_report', can_annotate:true, mr:null, analysis:null,
        presentation_id:null, page_version:null, report:build,
        notice:`${reason}；当前展示最近一次成功的正式构建报告，非最新 MR diff。`,
        projection:{strict_match:true, summary:build.summary, files:build.files}};
    }
    function refresh() {
      // Recovery callers await the same refresh instead of dropping their file request.
      if (refreshing) return refreshing;
      refreshing = refreshReport().finally(() => { refreshing = null; });
      return refreshing;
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
        document.getElementById('report-notice').textContent = next.notice || '';
        renderBuildMetadata();
        if (changed) {
          detailRequest++; selectedFileId = null; selectedFile = null;
          if (!savingLineMark) requestedFileId = null;
          renderReport(); renderDetail();
        } else if (permissionsChanged) renderDetail();
        setStatus(report.analysis || {status:'succeeded'});
        if (administrator) await refreshAdminState();
        return report;
      } catch (error) {
        detailRequest++;
        document.getElementById('content').hidden = true;
        const panel = document.getElementById('page-error'); panel.textContent = error.message; panel.hidden = false;
        return null;
      } finally {
        clearTimeout(refreshTimer); refreshTimer = setTimeout(refresh, 2000);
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
      partial.textContent = partial.hidden ? '' : `部分覆盖 ${summary.partially_covered} 行`;
      const marked = document.getElementById('marked-summary');
      marked.hidden = summary.marked_unreachable == null;
      marked.textContent = marked.hidden ? '' : `不可达（人工）${summary.marked_unreachable} 行`;
      document.getElementById('not-measurable').textContent = summary.not_measurable;
      document.getElementById('unknown').textContent = summary.unknown;
      document.getElementById('percent').textContent = summary.changed_line_coverage_percent == null ? '—' : `${summary.changed_line_coverage_percent.toFixed(2)}%`;
      document.getElementById('diff-title').textContent = report.mr ? '最新 MR 变更文件与新侧行' : '构建变更文件与新侧行';
      document.getElementById('report-meta').textContent = report.mr
        ? `MR !${report.mr.iid} · 提交 ${report.mr.diff.head_sha.slice(0, 8)} · ${report.projection.files.length} 个变更文件${report.report ? ' · 覆盖率 = Covered / (Covered + Uncovered)' : ''}`
        : `${report.projection.files.length} 个变更文件`;
      renderFiles();
    }
    function renderBuildMetadata() {
      // Package availability can change while the immutable diff snapshot stays the same.
      const build = report.report;
      if (!build) {
        document.getElementById('build-report-meta').textContent = report.build_count === 0
          ? '尚无构建包，暂无正式构建报告' : '尚无成功的正式构建报告';
        document.getElementById('updated-at').textContent = '尚无构建报告';
        return;
      }
      const android = build.coverage_engine === 'jacoco';
      document.querySelector('h1').textContent = android ? 'Android 变更行覆盖报告' : 'iOS 变更行覆盖报告';
      document.title = android ? 'Android Coverage Report' : 'iOS Coverage Report';
      const percent = build.summary.changed_line_coverage_percent;
      // One diff has one displayed ratio, including while an older report awaits reanalysis.
      const sameDiff = report.mr && build.build_diff && ['base_sha', 'start_sha', 'head_sha']
        .every(field => report.mr.diff[field] === build.build_diff[field]);
      const coverage = sameDiff && build.coverage_engine !== 'jacoco' ? '' : ` · 可测量覆盖率 ${percent == null ? '—' : `${percent.toFixed(2)}%`}`;
      document.getElementById('build-report-meta').textContent = `${build.coverage_engine === 'jacoco' ? `Android / JaCoCo · ${build.variant || '未知 variant'} · 全部可测指令命中才绿；partial 保红。历史来源为独立证据。 ` : ''}正式构建报告：Generation ${build.generation} · Build ${build.current_build_id}${build.build_diff ? ` · 提交 ${build.build_diff.head_sha.slice(0, 8)}` : ''}${coverage}`;
      document.getElementById('updated-at').textContent = build.updated_at ? `构建报告时间 ${new Date(build.updated_at).toLocaleString()}` : '—';
    }
    function markedSummary(counts) {
      return `未覆盖 ${counts.uncovered} 行，其中不可达（人工）${counts.marked_unreachable} 行`;
    }
    function renderFiles() {
      const onlyUncovered = document.getElementById('only-uncovered').checked;
      const files = [...report.projection.files, ...(report.report?.build_source_files || [])].filter(file => !onlyUncovered || file.uncovered > 0);
      const list = document.getElementById('file-list'); list.replaceChildren();
      for (const file of files) {
        const button = document.createElement('button'); button.className = `file${file.file_id === selectedFileId ? ' active' : ''}`;
        const path = document.createElement('div'); path.className = 'path'; path.textContent = file.kind === 'build_source' ? `完整 Build 源码（非 MR） · ${file.source_root_id} · ${file.repo_relative_path}` : file.repo_relative_path;
        const counts = document.createElement('div'); counts.className = 'counts'; counts.textContent = `✓ ${file.covered}  ✕ ${file.uncovered}  不可测 ${file.not_measurable || 0}  ? ${file.unknown}`;
        if (file.marked_unreachable != null) {
          counts.textContent = `✓ ${file.covered} · ${markedSummary(file)} · 不可测 ${file.not_measurable || 0} · ? ${file.unknown}`;
        }
        button.append(path, counts); button.addEventListener('click', () => loadFile(file.file_id)); list.append(button);
      }
      if (!files.length) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = '没有符合筛选条件的文件'; list.append(empty); }
      if (selectedFile && onlyUncovered && selectedFile.file.uncovered === 0) {
        if (requestedFileId === selectedFileId) requestedFileId = null;
        selectedFileId = null; selectedFile = null; renderDetail();
      }
    }
    async function loadFile(fileId, canRetry = true, selection = ++fileSelection) {
      requestedFileId = fileId;
      const snapshot = report;
      const request = ++detailRequest;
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
        selectedFile = next; selectedFileId = fileId; renderFiles(); renderDetail();
      } catch (error) {
        if (request !== detailRequest) return;
        if (error.code === 'presentation_expired' && canRetry) {
          const refreshed = await refresh();
          if (selection !== fileSelection || !refreshed ||
              !refreshed.projection.files.some(file => file.file_id === fileId)) return;
          await loadFile(fileId, false, selection);
          return;
        }
        const detail = document.getElementById('detail'); detail.replaceChildren(); const empty = document.createElement('div'); empty.className = 'empty error'; empty.textContent = error.message; detail.append(empty);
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
      status.textContent = '正在保存标注…';
      savingLineMark = true;
      renderDetail();
      try {
        await api(`/api/v1/cycles/${cycleId}/mr-line-marks`, {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
        status.textContent = payload.action === 'revoke' ? '已撤销标注' : '已标记为不可达';
      } catch (error) {
        status.textContent = error.code === 'presentation_expired'
          ? 'MR 展示已更新，请核对刷新后的行再操作。' : error.message;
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
    function renderDetail() {
      const detail = document.getElementById('detail'); detail.replaceChildren();
      if (!selectedFile) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = '选择一个文件查看变更行'; detail.append(empty); return; }
      const onlyUncovered = document.getElementById('only-uncovered').checked;
      const lines = selectedFile.lines.filter(line => !onlyUncovered || line.state === 'uncovered');
      if (!lines.length) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = '该文件没有符合筛选条件的变更行'; detail.append(empty); return; }
      for (const line of lines) {
        const row = document.createElement('div'); row.className = 'line-row';
        const number = document.createElement('div'); number.className = 'line-number'; number.textContent = line.new_line_number;
        const state = document.createElement('span');
        state.className = `badge badge-${line.marked_unreachable ? 'marked-unreachable' : line.state}`;
        state.textContent = line.marked_unreachable ? '不可达（人工）'
          : line.partially_covered ? '部分覆盖' : stateLabel(line.state);
        if (line.marked_unreachable) state.title = 'Marked Unreachable';
        const source = document.createElement('span'); source.className = 'badge source-badge'; source.textContent = sourceLabel(line.coverage_source || (line.instruction_evidence?.historical_evidence ? 'historical_inheritance' : line.state === 'covered' ? 'current_build' : 'none'), line.state);
        if (line.evidence) source.title = `来源 Build ${line.evidence.build_id} · ${line.evidence.git_sha || ''}`;
        if (line.instruction_evidence?.historical_evidence) source.title = line.instruction_evidence.historical_evidence.map(item => `Build ${item.build_id} · ${item.git_sha} · ${item.proof}`).join('\n');
        const code = document.createElement('div'); code.className = 'source'; code.textContent = line.source_text || '';
        row.append(number, state, source, code);
        if (report.can_manage_mr_line_marks && (line.can_mark_unreachable || line.marked_unreachable)) {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'mark-action';
          button.textContent = line.marked_unreachable ? '撤销标注' : '标记为不可达';
          button.disabled = savingLineMark;
          button.addEventListener('click', () => writeLineMark(line));
          row.append(button);
        }
        detail.append(row);
      }
    }
    document.getElementById('only-uncovered').addEventListener('change', () => { renderFiles(); renderDetail(); });
    document.getElementById('retry-analysis').addEventListener('click', async () => { try { await api(`/api/v1/cycles/${cycleId}/analysis/retry`, {method:'POST'}); await refreshAdminState(); } catch (error) { const panel = document.getElementById('page-error'); panel.textContent = error.message; panel.hidden = false; } });
    api('/api/v1/auth/session').then(payload => { administrator = payload.user.role === 'admin'; document.getElementById('retry-analysis').hidden = !administrator; }).catch(() => {}).finally(refresh);
