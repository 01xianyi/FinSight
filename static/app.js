(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const esc = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
    const icon = name => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
    const storagePrefix = `finsight:${document.body.dataset.userId}:`;
    const types = {'股票分析报告': ['完整公司研报', 'stock_analysis', 'file'], '前景分析': ['成长前景', 'prospect_analysis', 'chart'], '风险预测': ['风险洞察', 'risk_forecast', 'shield'], '行业市场分析': ['行业研究', 'industry_market', 'globe']};
    const read = (key, fallback) => {try {return JSON.parse(localStorage.getItem(storagePrefix + key)) ?? fallback;} catch {return fallback;}};
    const write = (key, value) => {try {localStorage.setItem(storagePrefix + key, JSON.stringify(value)); return true;} catch {return false;}};
    const state = {view:'home', reports:[], stock:null, type:'股票分析报告', report:null, markdown:'', watch:read('watch', []), favorites:new Set(read('favorites', [])), compare:new Set(), history:[], generation:null, answer:null, snapshot:null, range:30, peers:read('peers',[])};
    if (!Array.isArray(state.watch)) state.watch = [];
    if (!Array.isArray(state.peers)) state.peers = [];
    state.peers = state.peers.slice(0,10);
    let reportPollTimer;
    let searchController;
    let searchTimer;
    let snapshotController;
    let followChat = true;
    const peerSnapshots = new Map();
    const peerColors = ['#59846a','#b29457','#8a7bae','#b5684f','#5b8ba8','#a06a9c','#7d8a3c','#c07a68','#4f7f7a','#9a7b5a'];
    let peerRange = 30;
    let peerComparison;
    let peerSearchTimer;
    let peerSearchController;
    let reportHits = [];
    let reportHitIndex = -1;

    function toast(message, error = false) {
        const stack = $('toastStack');
        // 最多同时保留三条，新的在下、旧的自动退出，避免互相顶掉
        while (stack.children.length >= 3) stack.firstElementChild.remove();
        const item = document.createElement('div');
        item.className = `toast${error ? ' error' : ''}`;
        item.setAttribute('role', error ? 'alert' : 'status');
        item.setAttribute('aria-live', error ? 'assertive' : 'polite');
        item.innerHTML = icon(error ? 'info' : 'check') + `<span>${esc(message)}</span>`;
        stack.appendChild(item);
        setTimeout(() => {
            item.classList.add('leaving');
            setTimeout(() => item.remove(), 220);
        }, 4500);
    }

    async function requestJSON(url, options = {}) {
        const response = await fetch(url, options);
        // 服务端异常时可能返回 HTML 错误页，直接 .json() 会抛出难懂的解析错误
        const raw = await response.text();
        let data = {};
        if (raw) {
            try { data = JSON.parse(raw); }
            catch { data = {error: response.ok ? '返回内容无法解析，请稍后重试。' : `服务暂时不可用 (${response.status})`}; }
        }
        if (response.status === 401) {
            toast('登录已过期，请重新登录。', true);
            setTimeout(() => location.assign('/login'), 800);
        }
        if (!response.ok) {
            const error = new Error(data.error || `请求未完成 (${response.status})`);
            error.status = response.status;
            throw error;
        }
        return data;
    }

    function markdownHTML(content) {
        if (!window.marked || !window.DOMPurify) return `<pre>${esc(content)}</pre>`;
        return DOMPurify.sanitize(marked.parse(content), {FORBID_TAGS:['img', 'style', 'form'], FORBID_ATTR:['style']});
    }

    // 每个视图各自的滚动位置，来回切换时回到原处
    const viewScroll = {};
    function showView(view, focusHeading = true) {
        if (view !== 'research' && $('chatDialog').open) $('chatDialog').close();
        if (state.view && state.view !== view) viewScroll[state.view] = window.scrollY;
        const restoreY = viewScroll[view] || 0;
        state.view = view;
        document.body.classList.remove('focus-mode');
        $('focusButton').innerHTML = icon('expand') + ' 专注阅读';
        for (const name of ['home', 'library', 'research', 'compare', 'peers', 'pulse', 'health']) $(name + 'View').classList.toggle('hidden', name !== (view === 'favorites' ? 'library' : view));
        document.querySelectorAll('.nav-item').forEach(button => button.classList.toggle('active', button.dataset.view === view || (view === 'research' && button.dataset.view === 'home')));
        $('pageLabel').textContent = {home:'研究工作台', library:'报告库', favorites:'我的收藏', research:'深入研究', compare:'报告对照', peers:'公司对比', pulse:'公司动态', health:'公司体检'}[view] || view;
        if (view === 'library' || view === 'favorites') {
            $('libraryTitle').textContent = view === 'favorites' ? '留下，值得反复阅读的观点。' : '把研究，沉淀为判断。';
            $('libraryDescription').textContent = view === 'favorites' ? '你的收藏保存在当前浏览器，随时回到重要的研究。' : '回看每一份报告，发现观点如何随时间演进。';
            renderLibrary();
            loadLibrary();
        }
        if (view === 'peers') {renderPeerComparison(); renderPeerQuickPicks(); state.peers.forEach(stock => {if (!peerSnapshots.has(stock.code)) loadPeerSnapshot(stock);});}
        if (view === 'pulse') {loadPulse(state.stock || null);}
        if (view === 'health') {loadHealth(state.stock || null);}
        syncPageAssistant(view);
        syncBackToResearch();
        syncBackToCompare();
        if (view === 'compare') loadCompareIfNeeded();
        window.scrollTo({top:restoreY, behavior:'instant'});
        fitAssistant();
        if (focusHeading) focusViewHeading(view);
    }

    // 视图切换后把焦点交给当前视图的 h1（tabindex=-1），读屏会念出页面名
    function focusViewHeading(view) {
        const root = $( (view === 'favorites' ? 'library' : view) + 'View');
        const heading = root?.querySelector('h1');
        if (heading && !root.classList.contains('hidden')) heading.focus({preventScroll:true});
    }

    async function loadLibrary() {
        // 首次加载时给出骨架，避免"你的第一份研究还在前方"一闪而过
        if (!state.reports.length) {
            $('recentReports').innerHTML = '<div class="skeleton-list"><span></span><span></span><span></span></div>';
            $('reportTable').innerHTML = '<tr><td colspan="5" class="table-empty">正在读取报告库…</td></tr>';
        }
        try {
            const data = await requestJSON('/api/reports');
            state.reports = data.reports;
            $('statReports').textContent = String(state.reports.length).padStart(2, '0');
            $('navReportCount').textContent = state.reports.length;
            $('recentReports').innerHTML = state.reports.slice(0,4).map(report => `<button class="recent-item" data-open-report="${esc(report.filename)}"><span class="recent-icon">${icon(types[report.report_type]?.[2] || 'file')}</span><div><strong>${esc(report.stock_name)}</strong><small>${esc(types[report.report_type]?.[0])} · ${esc(report.created_at.slice(5,10))}</small></div>${icon('chevron')}</button>`).join('') || '<div class="loading-placeholder">你的第一份研究，还在前方。<br>选一只股票，开始积累自己的判断。</div>';
            renderLibrary();
            renderPeerQuickPicks();
        } catch (error) {
            $('recentReports').innerHTML = `<div class="loading-placeholder">${esc(error.message)}<br>刷新页面，再试一次。</div>`;
            toast('暂时无法加载报告库。', true);
        }
    }

    function renderLibrary() {
        const query = $('librarySearch').value.trim().toLowerCase();
        let reports = state.reports.filter(report => (state.view !== 'favorites' || state.favorites.has(report.filename)) && (!$('libraryType').value || report.report_type === $('libraryType').value) && `${report.stock_name} ${report.stock_code} ${report.report_type}`.toLowerCase().includes(query));
        if ($('librarySort').value === 'name') reports = reports.slice().sort((a,b) => a.stock_name.localeCompare(b.stock_name, 'zh-CN'));
        $('reportTable').innerHTML = reports.map(report => `<tr><td><div style="display:flex;align-items:center"><label class="compare-check-hit" title="选择进行对照"><input class="compare-check" type="checkbox" data-compare="${esc(report.filename)}" aria-label="选择 ${esc(report.stock_name)} 进行对照" ${state.compare.has(report.filename) ? 'checked' : ''}></label><button class="report-name" data-open-report="${esc(report.filename)}"><span class="recent-icon">${icon(types[report.report_type]?.[2] || 'file')}</span><span><strong>${esc(report.stock_name)}</strong><small>${esc(report.stock_code)}</small></span></button></div></td><td><span class="tag">${esc(types[report.report_type]?.[0] || report.report_type)}</span></td><td class="table-date">${esc(report.created_at)}</td><td><span class="tag${report.report_mode === 'structured_fallback' ? ' warning' : ''}">${report.report_mode === 'structured_fallback' ? '数据摘要' : '研究报告'}</span></td><td><div class="table-actions"><button class="icon-button ${state.favorites.has(report.filename) ? 'is-favorite' : ''}" data-favorite="${esc(report.filename)}" aria-label="${state.favorites.has(report.filename) ? '取消收藏' : '收藏'} ${esc(report.stock_name)}">${icon('star')}</button><button class="text-button" data-open-report="${esc(report.filename)}">阅读 ${icon('arrow')}</button><button class="text-button delete-report" data-delete-report="${esc(report.filename)}" data-stock-name="${esc(report.stock_name)}">删除</button></div></td></tr>`).join('') || '<tr><td colspan="5" class="table-empty">没有符合条件的报告。试试其他关键词，或开启一次新的研究。</td></tr>';
        $('libraryCount').textContent = `共 ${reports.length} 份报告 · 选中两份可并排对照`;
        $('compareBar').classList.toggle('hidden', !state.compare.size);
        $('compareCount').textContent = `已选择 ${state.compare.size} / 2 份报告`;
        $('compareButton').disabled = state.compare.size !== 2;
    }

    function toggleFavorite(filename) {
        if (!filename) return toast('报告完成后即可收藏。');
        if (state.favorites.has(filename)) state.favorites.delete(filename); else state.favorites.add(filename);
        write('favorites', [...state.favorites]);
        renderLibrary();
        $('favoriteReport').classList.toggle('is-favorite', state.favorites.has(state.report?.filename));
        toast(state.favorites.has(filename) ? '报告已加入收藏。' : '已取消收藏。');
    }

    async function deleteReport(filename, stockName) {
        const confirmed = window.confirm(`删除后，这份报告及其历史副本将无法恢复。确定删除「${stockName}」的研报吗？`);
        if (!confirmed) return;
        try {
            const result = await requestJSON('/api/reports/' + encodeURIComponent(filename), {method:'DELETE'});
            const deleted = new Set(result.deleted || [filename]);
            state.reports = state.reports.filter(report => !deleted.has(report.filename));
            state.favorites = new Set([...state.favorites].filter(item => !deleted.has(item)));
            state.compare = new Set([...state.compare].filter(item => !deleted.has(item)));
            write('favorites', [...state.favorites]);
            if (state.report && deleted.has(state.report.filename)) {
                state.report = null;
                state.markdown = '';
                state.history = [];
                resetChat();
                showView('library');
            }
            await loadLibrary();
            toast('报告已删除。');
        } catch (error) {toast(error.message, true);}
    }

    function renderWatchlist() {
        $('statWatch').textContent = String(state.watch.length).padStart(2, '0');
        $('watchlist').innerHTML = state.watch.map(stock => `<div class="watch-row"><button class="watch-item" data-watch-stock="${esc(stock.code)}"><span class="stock-initial">${esc(stock.name[0])}</span><span><strong>${esc(stock.name)}</strong><small>${esc(stock.code)}</small></span></button><button class="watch-remove" data-remove-watch="${esc(stock.code)}" aria-label="取消关注 ${esc(stock.name)}">${icon('close')}</button></div>`).join('') || '<p class="sidebar-empty">选中股票后，点击星标关注。<br>让值得研究的公司触手可及。</p>';
        $('watchButton').classList.toggle('is-favorite', !!state.stock && state.watch.some(stock => stock.code === state.stock.code));
        renderPeerQuickPicks();
        updateToolContext();
    }

    function toggleWatch() {
        if (!state.stock) return focusSearch();
        const index = state.watch.findIndex(stock => stock.code === state.stock.code);
        if (index >= 0) state.watch.splice(index,1); else state.watch.push({...state.stock});
        write('watch', state.watch);
        renderWatchlist();
        toast(index >= 0 ? '已取消关注。' : `${state.stock.name}已加入关注列表。`);
        loadWatchUpdates();
    }

    function focusSearch() {
        if ($('chatDialog').open) $('chatDialog').close();
        $('stockSearch').focus();
        $('stockSearch').select();
        if (!$('stockSearch').value) showSearchSuggestions();
    }

    function startResearch() {
        showView('home');
        $('researchBuilder').scrollIntoView({block:'center', behavior:'smooth'});
        if (state.stock) $('generateButton').focus({preventScroll:true});
        else {
            $('stockSearch').focus({preventScroll:true});
            $('stockSearch').select();
            if (!$('stockSearch').value) showSearchSuggestions();
        }
    }

    function showSearchSuggestions() {
        const suggestions = state.watch.length ? state.watch : [...new Map(state.reports.map(report => [report.stock_code, {code:report.stock_code, name:report.stock_name}])).values()].slice(0,5);
        renderSearchResults(suggestions, suggestions.length ? '从最近研究中选择标的' : '输入公司名称或六位股票代码');
    }

    function renderSearchResults(stocks, message = '') {
        $('searchResults').innerHTML = (message ? `<div class="search-message">${esc(message)}</div>` : '') + stocks.map(stock => `<button class="search-result" role="option" data-code="${esc(stock.code)}" data-name="${esc(stock.name)}">${icon('chart')}<strong>${esc(stock.name)}</strong><span>${esc(stock.code)}</span></button>`).join('');
        $('searchResults').classList.remove('hidden');
        $('stockSearch').setAttribute('aria-expanded','true');
    }

    async function searchStocks() {
        const query = $('stockSearch').value.trim();
        if (searchController) searchController.abort();
        if (!query) return showSearchSuggestions();
        searchController = new AbortController();
        renderSearchResults([], '正在寻找你的研究标的...');
        try {
            const data = await requestJSON('/api/search_stocks?q=' + encodeURIComponent(query), {signal:searchController.signal});
            renderSearchResults(data.results, data.results.length ? '' : '未找到标的，试试股票代码或完整名称。');
        } catch (error) {
            if (error.name !== 'AbortError') renderSearchResults([], '搜索暂不可用，请稍后再试。');
        }
    }

    function selectStock(stock, showHome = true) {
        if (!stock || !stock.code || !stock.name) {
            toast('没有找到这只标的，请从搜索结果中重新选择。', true);
            return;
        }
        // 生成中切换标的会丢掉等待进度，先问一句再切换
        if (state.generation && (state.stock?.code !== stock.code)) {
            const name = state.stock?.name || '当前标的';
            if (!window.confirm(`「${name}」的研究仍在进行。切换标的会停止这次的等待进度，研究报告仍会在后台完成。确定切换吗？`)) return;
        }
        stopGeneration(false);
        state.stock = {...stock};
        state.type = '股票分析报告';
        state.report = null;
        state.markdown = '';
        state.history = [];
        closeReportSearch(false);
        $('selectedStockName').textContent = stock.name;
        $('selectedStockCode').textContent = `${stock.code} · A 股上市公司`;
        $('selectedStockCard').querySelector('.stock-monogram').textContent = stock.name[0];
        $('changeStock').innerHTML = '更换标的 ' + icon('chevron');
        $('generateButton').disabled = false;
        $('watchButton').disabled = false;
        $('stockSearch').value = '';
        $('searchResults').classList.add('hidden');
        $('stockSearch').setAttribute('aria-expanded','false');
        resetChat();
        renderWatchlist();
        if (showHome) {
            showView('home');
            $('selectedStockCard').scrollIntoView({block:'nearest', behavior:'smooth'});
        }
        syncBackToResearch();
    }

    function selectType(type) {
        state.type = type;
    }

    function prepareResearch() {
        $('researchStockName').textContent = state.stock.name;
        $('researchStockCode').textContent = state.stock.code;
        $('researchTypeLabel').textContent = types[state.type][0];
        $('researchMeta').textContent = `${state.type} · 用数据连接判断`;
        showView('research');
        loadNotes();
        loadSnapshot();
    }

    function showReport(data) {
        const changed = state.report?.filename !== data.report_info?.filename;
        state.report = data.report_info;
        if (changed) resetChat();
        state.markdown = data.full_content;
        $('reportContent').innerHTML = markdownHTML(state.markdown);
        $('researchMeta').textContent = `更新于 ${data.creation_time} · ${state.type} · ${state.markdown.length.toLocaleString()} 字${state.report?.score != null ? ' · 评审 ' + state.report.score + '/100' : ''}`;
        const notice = state.report?.report_mode === 'structured_fallback' ? '这份报告是模型不可用时保留的数据摘要。可点击「更新报告」重新进行完整研究。' : data.is_stale ? '这是一份历史研究报告，数据与观点可能已发生变化。你可以保留它作参考，或更新研究。' : '';
        $('reportNotice').textContent = notice;
        $('reportNotice').classList.toggle('hidden', !notice);
        $('favoriteReport').classList.toggle('is-favorite', state.favorites.has(state.report?.filename));
        $('reportToc').innerHTML = '';
        const headings = [...$('reportContent').querySelectorAll('h1,h2')].filter((heading,index) => !(index === 0 && /报告/.test(heading.textContent)));
        headings.slice(0,15).forEach((heading,index) => {
            heading.id = `report-section-${index}`;
            const link = document.createElement('a');
            link.href = '#' + heading.id;
            link.textContent = heading.textContent;
            $('reportToc').appendChild(link);
        });
        if (!headings.length) $('reportToc').innerHTML = '<p class="muted">当前报告没有可导航的章节。</p>';
        $('questionInput').disabled = false;
        $('sendQuestion').disabled = false;
        document.querySelectorAll('[data-question]').forEach(button => button.disabled = false);
        if (!state.answer) setAnswerStatus('基于当前报告回答');
        fitAssistant();
    }

    async function openReport(filename) {
        // 先切到阅读页并给出占位，避免点击后长时间没有任何反应
        if (state.stock) prepareResearch();
        $('reportContent').innerHTML = `<div class="report-empty">${icon('file')}<h3>正在打开报告</h3><p>读取正文与元数据…</p></div>`;
        try {
            const data = await requestJSON('/read_report/' + encodeURIComponent(filename));
            const report = data.report_info;
            selectStock({code:report.stock_code, name:report.stock_name}, false);
            selectType(report.report_type);
            prepareResearch();
            showReport(data);
        } catch (error) {
            $('reportContent').innerHTML = `<div class="report-empty">${icon('info')}<h3>报告暂时打不开</h3><p>${esc(error.message)}</p></div>`;
            toast(error.message, true);
        }
    }

    async function generateReport(force = false) {
        if (!state.stock) return focusSearch();
        if (state.generation) return toast('当前研究正在进行，请稍候。');
        if (!force) state.type = '股票分析报告';
        const controller = new AbortController();
        state.generation = controller;
        state.generationTaskId = null;
        $('generateButton').disabled = true;
        $('regenerateButton').disabled = true;
        prepareResearch();
        // 新一轮开始：清掉上一轮的两位分析师卡片和正文，避免看起来像没重新跑
        const agentsNode = $('generationAgents');
        if (agentsNode) {agentsNode.innerHTML = ''; delete agentsNode.dataset.keep;}
        const streamNode = $('generationStream');
        if (streamNode) {streamNode.classList.add('hidden'); delete streamNode.dataset.stage;}
        const streamBody = $('generationStreamBody');
        if (streamBody) {streamBody.textContent = ''; delete streamBody.dataset.stage;}
        try {
            const filename = `${state.stock.code}_${state.stock.name}_${types[state.type][1]}.md`;
            if (!force) {
                // 复检已有报告也要发一次请求，先给用户一个可见的反馈
                $('reportContent').innerHTML = `<div class="report-empty">${icon('file')}<h3>正在检查已有研究</h3><p>若近期生成过同类报告，会直接打开，不必重复等待。</p></div>`;
                try {
                    const data = await requestJSON('/read_report/' + encodeURIComponent(filename), {signal:controller.signal});
                    if (!data.is_stale) {showReport(data); finishGeneration(); return;}
                } catch (error) {if (error.status !== 404) throw error;}
            }
            state.report = null;
            state.markdown = '';
            resetChat();
            $('reportContent').innerHTML = `<div class="report-empty">${icon('spark')}<h3>一份值得细读的研究，即将展开。</h3><p>两个视角依次写作、评审与修订，请稍候。</p></div>`;
            $('reportToc').innerHTML = '<p class="muted">研究完成后，章节将在这里出现。</p>';
            $('reportNotice').classList.add('hidden');
            $('generationPanel').classList.remove('hidden');
            updateProgress('fetch_data', 0);
            const data = await requestJSON('/generate_report', {method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal, body:JSON.stringify({stock_code:state.stock.code, stock_name:state.stock.name, report_type:state.type, force_regenerate:true})});
            const pending = {taskId:data.task_id, stock:{...state.stock}, type:state.type, startedAt:Date.now()};
            state.generationTaskId = data.task_id;
            write('pending', pending);
            checkReportStatus(pending, controller);
        } catch (error) {
            if (error.name === 'AbortError') return;
            finishGeneration(error.message);
            toast(error.message, true);
        }
    }

    function updateProgress(step, seconds, progress = {}) {
        const stages = {fetch_data:'正在收集行情与财务数据', draft_generation:'两个视角正在撰写初稿', judge_round_1:'正在交叉审阅研究初稿', revision_round:'吸收反馈，完善研究判断', judge_round_2:'正在评选最终研究报告', persist_result:'正在保存研究结果'};
        const statusText = stages[step] || '正在进行研究';
        if ($('generationStatus').textContent !== statusText) $('generationStatus').textContent = statusText;
        $('generationTime').textContent = `已用时 ${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒 · 好的研究值得耐心`;
        // 直接从 DOM 的 data-step 生成顺序，避免和模板不同步
        const items = [...document.querySelectorAll('#generationSteps li')];
        const ordered = items.map(item => item.dataset.step);
        const current = ordered.indexOf(step);
        items.forEach((item, index) => {
            item.classList.toggle('active', index === current);
            item.classList.toggle('done', index < current);
        });
        renderGenerationAgents(progress.agents, progress.scores);
        renderCollect(progress.collect, step);
    }

    // 数据采集阶段的逐项明细：抓什么、命中缓存还是重新抓、抓到多少
    const COLLECT_LABELS = {
        spot: '实时行情',
        history: '历史行情',
        financial: '财务指标',
        industry: '行业概况',
        web_search: '公开资料入口',
        notices: '公司公告',
        research: '券商研报',
        macro: '宏观经济指标',
        industry_board: '行业板块行情',
    };
    const COLLECT_ORDER = ['spot', 'history', 'financial', 'industry', 'notices', 'research', 'macro', 'industry_board', 'web_search'];

    function renderCollect(collect, step) {
        const node = $('generationCollect');
        if (!node) return;
        if (!collect || !Object.keys(collect).length) {
            node.classList.add('hidden');
            node.innerHTML = '';
            return;
        }
        node.classList.remove('hidden');
        const entries = COLLECT_ORDER.filter(key => collect[key]).map(key => [key, collect[key]]);
        const total = entries.length;
        const finished = entries.filter(([, e]) => ['done', 'cached', 'failed'].includes(e.state)).length;
        const rows = entries.map(([key, entry]) => {
            const label = COLLECT_LABELS[key] || key;
            let meta = '等待中';
            if (entry.state === 'running') meta = '正在抓取…';
            else if (entry.state === 'cached') meta = '使用缓存';
            else if (entry.state === 'failed') meta = '获取失败';
            else if (entry.state === 'done') meta = '已完成';
            const title = entry.state === 'failed' && entry.error ? ` title="${esc(entry.error)}"` : '';
            return `<div class="collect-row ${entry.state}"${title}><span class="collect-ico" aria-hidden="true"></span><span class="collect-name">${esc(label)}</span><span class="collect-meta">${esc(meta)}</span></div>`;
        }).join('');
        const bar = `<div class="collect-progress"><span>${finished} / ${total}</span><span class="collect-progress-bar"><i style="width:${total ? Math.round(finished / total * 100) : 0}%"></i></span></div>`;
        node.innerHTML = rows + bar;
        // 离开采集阶段后保留最后一次结果，但不再刷新
        if (step && step !== 'fetch_data' && finished >= total) node.dataset.keep = '1';
    }

    const AGENT_STATE_LABEL = {writing:'撰写初稿', revising:'参考反馈修订', done:'初稿完成', revised:'修订完成'};

    function renderGenerationAgents(agents, scores) {
        const node = $('generationAgents');
        if (!node) return;
        if (!agents || !agents.length) {
            if (!node.dataset.keep) node.innerHTML = '';
            return;
        }
        node.dataset.keep = '1';
        const round = scores?.round ? `第 ${scores.round} 轮评审` : '';
        node.innerHTML = agents.map(agent => {
            const score = agent.score ?? (agent.key === 'a' ? scores?.a : agent.key === 'b' ? scores?.b : null);
            const tone = typeof score === 'number' ? (score >= 85 ? 'high' : score >= 70 ? 'mid' : 'low') : '';
            return `<div class="generation-agent ${esc(agent.state || '')}" role="listitem">
                <span class="agent-dot"></span>
                <div class="agent-copy"><strong>${esc(agent.name)}</strong><small>${esc(agent.role)}</small></div>
                <span class="agent-state">${esc(AGENT_STATE_LABEL[agent.state] || '进行中')}</span>
                ${typeof score === 'number' ? `<span class="agent-score ${tone}">${score}<em>/100</em></span>` : ''}
            </div>`;
        }).join('') + (round ? `<div class="generation-round">${esc(round)}</div>` : '');
    }

    function finishGeneration(message = '') {
        state.generation = null;
        state.generationTaskId = null;
        clearTimeout(reportPollTimer);
        write('pending', null);
        $('generationPanel').classList.add('hidden');
        $('generateButton').disabled = !state.stock;
        $('regenerateButton').disabled = false;
        if (message && !state.markdown) $('reportContent').innerHTML = `<div class="report-empty">${icon('info')}<h3>研究暂未完成</h3><p>${esc(message)}</p></div>`;
        // 轮询可能在别的页面里结束，浮动入口要立刻从"正在生成"改回"返回当前研究"
        syncBackToResearch();
    }

    // 实时展示模型正在写的正文片段
    const STREAM_LABELS = {
        generator_a_v1: '财务分析师 · 初稿',
        generator_b_v1: '行业策略师 · 初稿',
        generator_a_v2: '财务分析师 · 修订稿',
        generator_b_v2: '行业策略师 · 修订稿',
        structured_fallback: '结构化数据摘要',
    };

    function renderGenerationStream(stream) {
        const node = $('generationStream');
        if (!node) return;
        const a = stream?.a || '';
        const b = stream?.b || '';
        if (!a && !b) { node.classList.add('hidden'); return; }
        node.classList.remove('hidden');
        const stage = String(stream?.stage || '');
        // 后端按阶段分槽位返回 text；旧响应没有 text 时退回按长度猜
        const text = typeof stream?.text === 'string' && stream.text ? stream.text : (b.length >= a.length ? b : a);
        const label = STREAM_LABELS[stage] || (b.length >= a.length ? '行业策略师 · 初稿' : '财务分析师 · 初稿');
        $('generationStreamLabel').textContent = label;
        const body = $('generationStreamBody');
        if (body.classList.contains('collapsed')) return;
        // 换阶段时正文整段换掉，滚回顶部从头读，否则会像"卡住不动"
        if (body.dataset.stage !== stage) {
            body.dataset.stage = stage;
            body.textContent = text.slice(-1800);
            body.scrollTop = 0;
            return;
        }
        const pinned = body.scrollHeight - body.scrollTop - body.clientHeight < 40;
        body.textContent = text.slice(-1800);
        if (pinned) body.scrollTop = body.scrollHeight;
    }

    function stopGeneration(notify = true) {
        if (!state.generation) return;
        // 任务是否已提交到后台，决定提示文案：没提交就谈"后台仍会完成"是误导
        const submitted = Boolean(state.generationTaskId);
        state.generation.abort();
        if (!submitted) {
            finishGeneration(notify ? '这次研究已取消，没有提交到后台。' : '');
            if (notify) toast('已取消，这次研究没有提交。');
            return;
        }
        finishGeneration(notify ? '已停止等待，后台研究仍会继续完成。你可以稍后到报告库查看。' : '');
        if (notify) toast('已停止等待，已提交的后台研究会继续完成。');
    }

    function checkReportStatus(pending, controller) {
        async function poll() {
            if (controller.signal.aborted) return;
            // 超时不直接判死：先问一次状态，任务很可能早已完成，只是页面关了很久
            const timedOut = Date.now() - pending.startedAt >= 30 * 60 * 1000;
            try {
                const data = await requestJSON('/report_status/' + pending.taskId, {signal:controller.signal});
                if (controller.signal.aborted) return;
                if (data.status === '失败') {const message = data.error || '研究未完成，请重新尝试。'; finishGeneration(message); toast(message, true); return;}
                if (data.status === '完成') {
                    const report = await requestJSON('/read_report/' + encodeURIComponent(data.filename), {signal:controller.signal});
                    if (controller.signal.aborted) return;
                    showReport(report);
                    finishGeneration();
                    toast(data.report_mode === 'structured_fallback' ? '已保存数据摘要，可稍后更新完整报告。' : '研究完成，现在可以细读或追问。');
                    loadLibrary();
                    loadSnapshot();
                    return;
                }
                if (timedOut) {
                    finishGeneration('等待已超时，后台研究可能仍在继续。请稍后到报告库查看。');
                    toast('等待已超时。后台研究可能仍在继续，请稍后到报告库查看。', true);
                    return;
                }
                updateProgress(data.progress?.step || 'fetch_data', Math.floor((Date.now() - pending.startedAt) / 1000), data.progress || {});
                renderGenerationStream(data.stream);
            } catch (error) {
                if (controller.signal.aborted) return;
                if ([401,404].includes(error.status)) {finishGeneration(error.message); toast(error.message, true); return;}
                if (timedOut) {
                    finishGeneration('等待已超时，后台研究可能仍在继续。请稍后到报告库查看。');
                    toast('等待已超时。后台研究可能仍在继续，请稍后到报告库查看。', true);
                    return;
                }
                pending.failures = (pending.failures || 0) + 1;
                // 连续失败逐级升级提示：先是"重连中"，再明确提示网络问题，但继续等待
                if (pending.failures < 3) {
                    $('generationStatus').textContent = '连接暂时中断，正在重新查询进度';
                } else if (pending.failures === 3) {
                    $('generationStatus').textContent = '网络似乎不稳定，仍在后台等待结果';
                    toast('网络连接不稳定，仍在等待后台研究完成。', true);
                } else {
                    $('generationStatus').textContent = `网络不稳定，已重试 ${pending.failures} 次 · 后台研究仍在进行`;
                }
                reportPollTimer = setTimeout(poll, Math.min(2000 * pending.failures, 8000));
                return;
            }
            pending.failures = 0;
            reportPollTimer = setTimeout(poll, 2000);
        }
        poll();
    }

    async function loadSnapshot(refresh = false) {
        if (!state.stock) return;
        if (snapshotController) snapshotController.abort();
        const controller = new AbortController();
        snapshotController = controller;
        state.snapshot = null;
        $('stockPrice').textContent = '—';
        $('stockChange').textContent = '';
        $('priceDate').textContent = '获取公开行情中';
        $('priceChart').innerHTML = '<div class="chart-empty">正在整理价格走势...</div>';
        $('refreshSnapshot').disabled = true;
        try {
            state.snapshot = await requestJSON('/api/stock_snapshot?code=' + encodeURIComponent(state.stock.code) + (refresh ? '&refresh=1' : ''), {signal:controller.signal});
            if (controller.signal.aborted) return;
            renderChart();
        } catch (error) {
            if (controller.signal.aborted) return;
            $('priceChart').innerHTML = '<div class="chart-empty">行情暂不可用，报告阅读与问答仍可继续。</div>';
            $('priceDate').textContent = '价格数据暂缺';
        } finally {if (!controller.signal.aborted) $('refreshSnapshot').disabled = false;}
    }

    function renderChart() {
        const data = state.snapshot;
        const records = (data?.history?.records || []).filter(row => row['收盘'] != null && Number.isFinite(Number(row['收盘']))).slice(-state.range);
        $('priceDate').textContent = data?.price_date ? `数据截至 ${data.price_date}` : '暂无可用价格数据';
        if (records.length < 2) { $('priceChart').innerHTML = '<div class="chart-empty">当前没有足够的价格数据，可点击右上角刷新。</div>'; return; }
        const closes = records.map(row => Number(row['收盘']));
        const min = Math.min(...closes), max = Math.max(...closes), spread = max - min || max * .01 || 1;
        const points = closes.map((value,index) => [index / (closes.length-1) * 620 + 5, 100 - (value-min) / spread * 82]);
        const path = points.map((point,index) => `${index ? 'L' : 'M'}${point[0].toFixed(2)} ${point[1].toFixed(2)}`).join(' ');
        const change = (closes[closes.length-1] / closes[0] - 1) * 100;
        $('stockPrice').textContent = closes[closes.length-1].toFixed(2);
        $('stockChange').textContent = `${change >= 0 ? '+' : ''}${change.toFixed(2)}% · 所选区间`;
        $('stockChange').classList.toggle('down',change < 0);
        $('priceChart').innerHTML = `<svg viewBox="0 0 630 112" preserveAspectRatio="none" role="img" aria-label="${esc(state.stock.name)}最近${records.length}日收盘价走势"><defs><linearGradient id="priceGradient" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#b9d4a7" stop-opacity=".4"/><stop offset="1" stop-color="#e6f0df" stop-opacity=".08"/></linearGradient></defs><path d="M0 28H630M0 65H630M0 102H630" stroke="#edf2e6" stroke-width=".6"/><path d="${path} L625 110 L5 110Z" fill="url(#priceGradient)"/><path d="${path}" fill="none" stroke="#8aac74" stroke-width="1.7" vector-effect="non-scaling-stroke"/><line id="chartCursor" x1="0" x2="0" y1="0" y2="110" stroke="#afc49b" stroke-dasharray="3 3" opacity="0"/><circle id="chartDot" r="3" fill="#6b9651" stroke="#fff" stroke-width="1" opacity="0"/></svg><div class="chart-tooltip hidden" id="chartTooltip"></div>`;
        const chart = $('priceChart');
        chart.onmousemove = event => {
            const rect = chart.getBoundingClientRect();
            const index = Math.max(0,Math.min(records.length-1,Math.round((event.clientX-rect.left) / rect.width * (records.length-1))));
            const point = points[index];
            $('chartCursor').setAttribute('x1',point[0]); $('chartCursor').setAttribute('x2',point[0]); $('chartCursor').setAttribute('opacity','1');
            $('chartDot').setAttribute('cx',point[0]); $('chartDot').setAttribute('cy',point[1]); $('chartDot').setAttribute('opacity','1');
            $('chartTooltip').textContent = `${records[index]['日期']} · ¥ ${closes[index].toFixed(2)}`;
            $('chartTooltip').classList.remove('hidden');
        };
        chart.onmouseleave = () => { $('chartCursor')?.setAttribute('opacity','0'); $('chartDot')?.setAttribute('opacity','0'); $('chartTooltip')?.classList.add('hidden'); };
    }

    function noteKey() {return state.stock ? `notes:${state.stock.code.split('.')[0]}:${types[state.type][1]}` : '';}
    function loadNotes() {
        $('researchNotes').value = read(noteKey(), '');
        $('noteCount').textContent = `${$('researchNotes').value.length} / 6000`;
        $('noteStatus').textContent = '自动保存在本浏览器';
    }

    function fitAssistant() {
        if (state.view !== 'research') return;
        const top = Math.max(105, $('researchAssistant').getBoundingClientRect().top);
        const height = Math.max(340, window.innerHeight - top - 18) + 'px';
        if ($('researchAssistant').style.height !== height) {
            $('researchAssistant').style.height = height;
            if (followChat) scrollChatToLatest();
        }
    }

    function resizeComposer() {
        $('questionInput').style.height = '52px';
        $('questionInput').style.height = Math.min(116, Math.max(52, $('questionInput').scrollHeight)) + 'px';
    }

    function setAnswerStatus(message, busy = false) {
        $('assistantStatus').textContent = message;
        $('assistantStatus').title = message;
        $('assistantHeading').classList.toggle('busy', busy);
    }

    function scrollChatToLatest() {
        followChat = true;
        $('chatMessages').scrollTop = $('chatMessages').scrollHeight;
        $('chatPosition').classList.add('hidden');
    }

    function updateChatPosition() {
        const messages = $('chatMessages');
        followChat = messages.scrollHeight - messages.clientHeight - messages.scrollTop <= 48;
        $('chatPosition').classList.toggle('hidden', followChat || !messages.querySelector('.message'));
    }

    function resetChat() {
        state.answer?.abort();
        state.answer = null;
        state.history = [];
        $('chatMessages').innerHTML = '<div class="chat-welcome">从报告出发，问得更深入。<span>你可以追问观点、比较风险，或核实关键数据。</span></div>';
        $('questionInput').value = '';
        resizeComposer();
        $('questionInput').disabled = !state.report;
        $('sendQuestion').disabled = !state.report;
        $('sendQuestion').classList.remove('hidden');
        $('stopAnswer').classList.add('hidden');
        $('questionSuggestions').classList.remove('hidden');
        $('chatPosition').classList.add('hidden');
        $('exportChat').disabled = true;
        followChat = true;
        setAnswerStatus(state.report ? '基于当前报告回答' : '研究完成后可以提问');
        document.querySelectorAll('[data-question]').forEach(button => button.disabled = !state.report);
    }

    function messageBubble(role, text = '') {
        const item = document.createElement('div');
        item.className = `message ${role}`;
        item.dataset.raw = text;
        item.innerHTML = `<div class="message-header">${icon(role === 'user' ? 'chat' : 'spark')}${role === 'user' ? '你' : 'FinSight AI'}</div><div class="message-body"></div>`;
        item.querySelector('.message-body').textContent = text;
        $('chatMessages').querySelector('.chat-welcome')?.remove();
        $('chatMessages').appendChild(item);
        $('exportChat').disabled = false;
        return item;
    }

    async function submitQuestion(event) {
        event?.preventDefault();
        const question = $('questionInput').value.trim();
        if (!question || !state.report || state.answer) return;
        const controller = new AbortController();
        state.answer = controller;
        const reportIdentity = state.report.filename;
        $('questionSuggestions').classList.add('hidden');
        $('tocPanel').open = false;
        if (!$('chatDialog').open) {
            const top = $('researchAssistant').getBoundingClientRect().top;
            if (top > 110) window.scrollBy({top:top - 105, behavior:'instant'});
            fitAssistant();
        }
        followChat = true;
        setAnswerStatus('正在整理报告与数据', true);
        const userBubble = messageBubble('user', question);
        $('questionInput').value = '';
        resizeComposer();
        $('sendQuestion').classList.add('hidden');
        $('stopAnswer').classList.remove('hidden');
        const bubble = messageBubble('assistant');
        const content = bubble.querySelector('.message-body');
        content.innerHTML = '<span class="typing-indicator"><i></i><i></i><i></i></span>';
        scrollChatToLatest();
        let answer = '';
        let failure = false;
        let renderFrame = null;
        const paintAnswer = () => {
            if (!content.isConnected || state.answer !== controller) return;
            content.innerHTML = markdownHTML(answer);
            bubble.dataset.raw = answer;
            if (followChat) scrollChatToLatest();
        };
        const render = () => {
            if (renderFrame === null) renderFrame = requestAnimationFrame(() => {renderFrame = null; paintAnswer();});
        };
        try {
            const response = await fetch('/ask_question_stream', {method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal, body:JSON.stringify({stock_code:state.stock.code, stock_name:state.stock.name, report_type:state.type, question, conversation_history:state.history})});
            if (!response.ok) throw new Error((await response.json()).error || '问答暂不可用');
            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            function consume(block) {
                const payload = block.split(/\r?\n/).filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n');
                if (!payload || payload === '[DONE]') return;
                let data;
                try {data = JSON.parse(payload);} catch {return;}
                if (data.status === 'error') throw new Error(data.error || '未能生成回答');
                if (data.event === 'status' && state.answer === controller) setAnswerStatus('正在整合报告与财务数据', true);
                if (data.event === 'answer_chunk') {answer += data.details?.chunk || ''; if (state.answer === controller) setAnswerStatus('正在生成回答', true); render();}
                if (data.status === 'completed' && data.answer) {answer = data.answer; render();}
            }
            while (true) {
                const {done,value} = await reader.read();
                if (done) break;
                buffer += decoder.decode(value,{stream:true});
                const blocks = buffer.split(/\r?\n\r?\n/);
                buffer = blocks.pop();
                blocks.forEach(consume);
            }
            buffer += decoder.decode();
            if (buffer.trim()) consume(buffer);
            if (!answer) throw new Error('未能获取回答，请再试一次。');
        } catch (error) {
            if (error.name === 'AbortError') {
                if (!answer) content.textContent = '回答已停止。';
            } else {
                failure = true;
                if (answer) {
                    paintAnswer();
                    const notice = document.createElement('p'); notice.className = 'message-error';
                    notice.textContent = '回答中断，已保留收到的内容。' + error.message;
                    content.appendChild(notice);
                } else {
                    content.innerHTML = `<p class="message-error">${esc(error.message)}</p>`;
                    const retry = document.createElement('button');
                    retry.type = 'button';
                    retry.className = 'text-button answer-retry';
                    retry.textContent = '重新提问';
                    retry.onclick = () => {
                        // 连同这次提问的气泡一起撤掉，避免重试后同一个问题重复出现
                        bubble.remove();
                        userBubble?.remove();
                        $('questionInput').value = question;
                        submitQuestion();
                    };
                    content.appendChild(retry);
                }
                toast(error.message,true);
            }
        } finally {
            if (renderFrame !== null) cancelAnimationFrame(renderFrame);
            if (!failure && answer) paintAnswer();
            if (state.report?.filename === reportIdentity && !failure && answer && !controller.signal.aborted) {
                state.history.push({role:'user',content:question},{role:'assistant',content:answer});
                const copy = document.createElement('button');
                copy.className = 'message-copy';
                copy.innerHTML = icon('copy') + ' 复制回答';
                copy.onclick = async () => {
                    if (await copyText(answer)) {
                        copy.innerHTML = icon('check') + ' 已复制';
                        setTimeout(() => {copy.innerHTML = icon('copy') + ' 复制回答';}, 1800);
                    }
                };
                const actions = document.createElement('div'); actions.className = 'message-actions';
                actions.append(copy);
                bubble.appendChild(actions);
                if (followChat) scrollChatToLatest();
            }
            if (state.answer === controller) {
                state.answer = null;
                $('sendQuestion').classList.remove('hidden');
                $('stopAnswer').classList.add('hidden');
                setAnswerStatus(controller.signal.aborted ? '已停止生成，可继续追问' : failure ? '回答未完成，可以重试' : '回答完成，可以继续追问');
            }
        }
    }

    async function copyText(content) {
        if (!content) return toast('先打开一份研究报告。');
        try {await navigator.clipboard.writeText(content); toast('已复制到剪贴板。'); return true;} catch {toast('浏览器未允许复制，请手动选择正文。',true); return false;}
    }

    function downloadReport() {
        if (!state.markdown) return toast('先打开一份研究报告。');
        const url = URL.createObjectURL(new Blob([state.markdown],{type:'text/markdown;charset=utf-8'}));
        const link = document.createElement('a'); link.href = url; link.download = state.report.filename;
        document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url),1000);
        toast('报告已开始下载。');
    }

    // 已渲染的那两份报告，避免每次回到对照页都重新拉一遍
    let compareLoadedKey = '';

    async function loadCompareIfNeeded(force = false) {
        const key = [...state.compare].sort().join('|');
        if (!force && key && key === compareLoadedKey) return;
        compareLoadedKey = '';
        // 两份长报告要拉几秒，先给出骨架，不能只把按钮变灰
        $('compareDocuments').innerHTML = '<section class="panel compare-document"><div class="skeleton-list"><span></span><span></span><span></span></div></section>'.repeat(2);
        try {
            const documents = await Promise.all([...state.compare].map(filename => requestJSON('/read_report/' + encodeURIComponent(filename))));
            $('compareDocuments').innerHTML = documents.map(data => `<section class="panel compare-document"><div class="compare-heading"><div><h3>${esc(data.report_info.stock_name)}</h3><small>${esc(data.report_info.report_type)} · ${esc(data.report_info.created_at)} · ${data.full_content.length.toLocaleString()} 字</small></div><button class="text-button" data-open-report="${esc(data.filename)}">深入阅读 ${icon('arrow')}</button></div><article class="markdown-body">${markdownHTML(data.full_content)}</article></section>`).join('');
            compareLoadedKey = key;
        } catch (error) {
            $('compareDocuments').innerHTML = '<p class="muted">对照内容加载失败，请返回报告库重新选择。</p>';
            toast(error.message,true);
        } finally {
            $('compareButton').disabled = state.compare.size !== 2;
            // 渲染完成后才决定浮动的"返回对照"要不要出现
            syncBackToCompare();
        }
    }

    async function compareReports() {
        if (state.compare.size !== 2) return;
        $('compareButton').disabled = true;
        showView('compare');
        await loadCompareIfNeeded(true);
    }

    function knownStocks() {
        const stocks = [...state.reports.map(report => ({code:report.stock_code,name:report.stock_name})),...state.watch,...state.peers,...(state.stock ? [state.stock] : [])];
        return [...new Map(stocks.map(stock => [stock.code.split('.')[0],{code:stock.code.split('.')[0],name:stock.name}])).values()];
    }

    function updateToolContext() {
        $('peerUseCurrent').disabled = !state.stock;
    }

    function downloadText(content, filename, type = 'text/markdown;charset=utf-8') {
        const url = URL.createObjectURL(new Blob([content],{type}));
        const link = document.createElement('a'); link.href = url; link.download = filename;
        document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url),1000);
    }

    function localDate() {return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());}

    function renderPeerQuickPicks() {
        const selected = new Set(state.peers.map(stock => stock.code));
        const stocks = knownStocks().filter(stock => !selected.has(stock.code)).slice(0,6);
        $('peerQuickPicks').innerHTML = stocks.length ? '<span>从已有研究中添加</span>' + stocks.map(stock => `<button data-peer-add="${esc(stock.code)}" data-name="${esc(stock.name)}" ${state.peers.length >= 10 ? 'disabled' : ''}>${icon('plus')}${esc(stock.name)}</button>`).join('') : '<span>也可以直接搜索其他 A 股公司。</span>';
    }

    function closePeerSearch() {
        clearTimeout(peerSearchTimer);
        peerSearchController?.abort();
        $('peerResults').classList.add('hidden');
        $('peerSearch').setAttribute('aria-expanded','false');
    }

    async function addPeer(stock) {
        const company = {code:stock.code.split('.')[0],name:stock.name};
        if (state.peers.some(item => item.code === company.code)) return toast('这家公司已经在对比中了。');
        if (state.peers.length >= 10) return toast('一次对比最多十家公司，可先移除一家公司。');
        state.peers.push(company);
        write('peers',state.peers);
        $('peerSearch').value = '';
        closePeerSearch();
        renderPeerQuickPicks();
        await loadPeerSnapshot(company);
    }

    async function loadPeerSnapshot(stock, refresh = false) {
        const entry = {loading:true};
        peerSnapshots.set(stock.code,entry);
        renderPeerComparison();
        try {
            const data = await requestJSON('/api/stock_snapshot?code=' + encodeURIComponent(stock.code) + (refresh ? '&refresh=1' : ''));
            if (peerSnapshots.get(stock.code) === entry) {entry.data = data; entry.error = '';}
        } catch (error) {if (peerSnapshots.get(stock.code) === entry) entry.error = error.message;}
        finally {entry.loading = false; renderPeerComparison();}
    }

    function renderPeerComparison() {
        $('peerCount').textContent = `${state.peers.length} / 10 家公司`;
        $('refreshPeers').disabled = !state.peers.length || state.peers.some(stock => peerSnapshots.get(stock.code)?.loading);
        const series = state.peers.map((stock,index) => {
            const rows = (peerSnapshots.get(stock.code)?.data?.history?.records || []).filter(row => row['日期'] && row['收盘'] != null && Number.isFinite(Number(row['收盘'])) && Number(row['收盘']) > 0);
            return {...stock,color:peerColors[index],prices:new Map(rows.map(row => [String(row['日期']),Number(row['收盘'])]))};
        }).filter(stock => stock.prices.size >= 2);
        const dates = series.length >= 2 ? [...series[0].prices.keys()].filter(date => series.every(stock => stock.prices.has(date))).sort().slice(-peerRange) : [];
        peerComparison = dates.length >= 2 ? {dates,series:series.map(stock => {
            const closes = dates.map(date => stock.prices.get(date));
            const returns = closes.map(price => (price / closes[0] - 1) * 100);
            let peak = closes[0],drawdown = 0;
            closes.forEach(price => {peak = Math.max(peak,price); drawdown = Math.max(drawdown,(1-price/peak)*100);});
            return {...stock,closes,returns,drawdown};
        })} : null;
        $('exportPeers').disabled = !peerComparison;
        $('peerLegend').innerHTML = peerComparison ? peerComparison.series.map(stock => `<span style="--peer-color:${stock.color}"><i></i>${esc(stock.name)}</span>`).join('') : '';
        $('peerInterval').textContent = peerComparison ? `${dates[0]} — ${dates[dates.length-1]} · ${dates.length} 个共同交易日 · 起点 0%` : '首个共同交易日归零 · 历史收盘价比较';
        if (!peerComparison) {
            const pending = state.peers.some(stock => peerSnapshots.get(stock.code)?.loading);
            const title = pending ? '正在对齐行情数据…' : state.peers.length < 2 ? '先放入两家公司。' : '当前数据还不足以对齐。';
            $('peerChart').innerHTML = `<div class="tool-empty">${icon('compare')}<h3>${title}</h3><p>${state.peers.length < 2 ? '从搜索、关注列表或最近研究中添加，比较才有意义。' : '需要至少两家公司、两个共同交易日。可刷新行情或更换公司。'}</p></div>`;
            $('peerChart').onmousemove = null;
            $('peerChart').onmouseleave = null;
        } else {
            const values = peerComparison.series.flatMap(stock => stock.returns);
            const low = Math.min(0,...values),high = Math.max(0,...values),spread = high-low || 2;
            const minimum = low-spread*.14,maximum = high+spread*.14;
            const y = value => 222-(value-minimum)/(maximum-minimum)*202;
            const x = index => 52+index/(dates.length-1)*824;
            const grid = Array.from({length:5},(_,index) => {const value = minimum+(maximum-minimum)*index/4; return `<path d="M52 ${y(value)}H876" stroke="#e7ecdf"/><text x="43" y="${y(value)+4}" text-anchor="end">${value.toFixed(1)}%</text>`;}).join('');
            const lines = peerComparison.series.map(stock => `<path class="peer-line" stroke="${stock.color}" d="${stock.returns.map((value,index) => `${index ? 'L' : 'M'}${x(index).toFixed(2)} ${y(value).toFixed(2)}`).join(' ')}"/>`).join('');
            $('peerChart').innerHTML = `<svg viewBox="0 0 900 260" preserveAspectRatio="none" role="img" aria-label="${esc(peerComparison.series.map(stock => stock.name).join('、'))}在${dates.length}个共同交易日的相对收益比较">${grid}<path d="M52 ${y(0)}H876" stroke="#9eb38d" stroke-dasharray="4 4"/>${lines}<line id="peerCursor" y1="15" y2="222" stroke="#a6b899" stroke-dasharray="3 3" opacity="0"/><text x="52" y="250">${esc(dates[0])}</text><text x="876" y="250" text-anchor="end">${esc(dates[dates.length-1])}</text></svg><div id="peerTooltip" class="peer-tooltip hidden"></div>`;
            $('peerChart').onmousemove = event => {
                const rect = $('peerChart').getBoundingClientRect();
                const index = Math.max(0,Math.min(dates.length-1,Math.round(((event.clientX-rect.left)/rect.width*900-52)/824*(dates.length-1))));
                $('peerCursor').setAttribute('x1',x(index)); $('peerCursor').setAttribute('x2',x(index)); $('peerCursor').setAttribute('opacity','1');
                $('peerTooltip').textContent = dates[index] + '\n' + peerComparison.series.map(stock => `${stock.name}  ¥ ${stock.closes[index].toFixed(2)}  ${stock.returns[index] >= 0 ? '+' : ''}${stock.returns[index].toFixed(2)}%`).join('\n');
                $('peerTooltip').classList.remove('hidden');
            };
            $('peerChart').onmouseleave = () => {$('peerCursor').setAttribute('opacity','0'); $('peerTooltip').classList.add('hidden');};
        }
        $('peerCards').innerHTML = state.peers.map((stock,index) => {
            const entry = peerSnapshots.get(stock.code);
            const matched = peerComparison?.series.find(item => item.code === stock.code);
            const change = matched?.returns.at(-1);
            return `<section class="panel peer-card" style="--peer-color:${peerColors[index]}"><div class="peer-card-header"><i class="peer-color"></i><div><h3>${esc(stock.name)}</h3><small>${esc(stock.code)}</small></div><button class="icon-button" data-remove-peer="${esc(stock.code)}" aria-label="移除 ${esc(stock.name)}">${icon('close')}</button></div>${matched ? `<dl><div><dt>区间涨跌幅</dt><dd class="${change >= 0 ? 'value-up' : 'value-down'}">${change >= 0 ? '+' : ''}${change.toFixed(2)}%</dd></div><div><dt>区间最大回撤</dt><dd>${matched.drawdown ? '-' : ''}${matched.drawdown.toFixed(2)}%</dd></div><div><dt>对齐区间末收盘价</dt><dd>¥ ${matched.closes.at(-1).toFixed(2)}</dd></div></dl>` : `<p class="peer-pending">${entry?.loading ? '正在读取公开历史行情…' : entry?.error ? '读取失败，请点击刷新重试。' : entry?.data && !series.some(item => item.code === stock.code) ? '没有足够的历史收盘价，可点击刷新重试。' : '等待其他公司就绪，并确认交易日期可以对齐。'}</p>`}</section>`;
        }).join('');
    }

    function renderPeerSearch(stocks, message = '') {
        $('peerResults').innerHTML = (message ? `<div class="tool-search-message">${esc(message)}</div>` : '') + stocks.map(stock => `<button class="tool-search-option" role="option" data-peer-add="${esc(stock.code)}" data-name="${esc(stock.name)}">${icon('plus')}<strong>${esc(stock.name)}</strong><small>${esc(stock.code)}</small></button>`).join('');
        $('peerResults').classList.remove('hidden');
        $('peerSearch').setAttribute('aria-expanded','true');
    }

    async function searchPeers() {
        peerSearchController?.abort();
        const query = $('peerSearch').value.trim();
        if (!query) return renderPeerSearch(knownStocks().slice(0,6),'从已有研究中选择，或搜索其他公司');
        const controller = new AbortController(); peerSearchController = controller;
        renderPeerSearch([],'正在查找公司…');
        try {const data = await requestJSON('/api/search_stocks?q=' + encodeURIComponent(query),{signal:controller.signal}); if (!controller.signal.aborted) renderPeerSearch(data.results,data.results.length ? '' : '没有找到公司，试试名称或六位代码。');}
        catch (error) {if (error.name !== 'AbortError') renderPeerSearch([],'搜索暂不可用，请稍后重试。');}
    }

    function exportPeerComparison() {
        if (!peerComparison) return;
        const cell = value => '"' + String(value).replaceAll('"','""') + '"';
        const {dates,series} = peerComparison;
        const rows = [['日期',...series.flatMap(stock => [`${stock.name}（${stock.code}）收盘价`,`${stock.name}相对涨跌幅%`])],...dates.map((date,index) => [date,...series.flatMap(stock => [stock.closes[index].toFixed(2),stock.returns[index].toFixed(4)])])];
        downloadText('\uFEFF' + rows.map(row => row.map(cell).join(',')).join('\r\n'),`FinSight_公司对比_${localDate()}.csv`,'text/csv;charset=utf-8');
    }

    function clearReportHighlights() {
        $('reportContent').querySelectorAll('mark.report-hit').forEach(mark => mark.replaceWith(document.createTextNode(mark.textContent)));
        $('reportContent').normalize();
        reportHits = []; reportHitIndex = -1;
    }

    function closeReportSearch(focus = true) {
        clearReportHighlights();
        $('reportFindbar').classList.add('hidden');
        $('reportQuery').value = '';
        $('reportMatches').textContent = '输入关键词';
        $('previousMatch').disabled = $('nextMatch').disabled = true;
        $('findReport').setAttribute('aria-expanded','false');
        if (focus) $('findReport').focus({preventScroll:true});
    }

    function openReportSearch() {
        if (!state.report) return toast('报告完成后可以检索正文。');
        $('reportFindbar').classList.remove('hidden');
        $('findReport').setAttribute('aria-expanded','true');
        $('reportQuery').focus(); $('reportQuery').select();
    }

    function moveReportMatch(offset) {
        if (!reportHits.length) return;
        reportHits[reportHitIndex]?.classList.remove('current');
        reportHitIndex = (reportHitIndex+offset+reportHits.length)%reportHits.length;
        reportHits[reportHitIndex].classList.add('current');
        reportHits[reportHitIndex].scrollIntoView({block:'center',behavior:'instant'});
        $('reportMatches').textContent = `${reportHitIndex+1} / ${reportHits.length}`;
    }

    function searchReportText() {
        clearReportHighlights();
        const query = $('reportQuery').value.trim().toLowerCase();
        if (query) {
            const walker = document.createTreeWalker($('reportContent'),NodeFilter.SHOW_TEXT);
            const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
            for (const node of nodes) {
                const text = node.textContent,lower = text.toLowerCase();
                if (!lower.includes(query)) continue;
                const fragment = document.createDocumentFragment(); let start = 0,index;
                while ((index = lower.indexOf(query,start)) >= 0) {
                    fragment.append(document.createTextNode(text.slice(start,index)));
                    const mark = document.createElement('mark'); mark.className = 'report-hit'; mark.textContent = text.slice(index,index+query.length);
                    fragment.append(mark); reportHits.push(mark); start = index+query.length;
                }
                fragment.append(document.createTextNode(text.slice(start))); node.replaceWith(fragment);
            }
        }
        $('previousMatch').disabled = $('nextMatch').disabled = !reportHits.length;
        $('reportMatches').textContent = query ? '没有匹配内容' : '输入关键词';
        if (reportHits.length) moveReportMatch(1);
    }

    function exportConversation() {
        const messages = [...$('chatMessages').querySelectorAll('.message')];
        if (!messages.length) return;
        const content = `# ${state.stock?.name || 'FinSight'} · 研究对话\n\n报告方向：${state.type}\n\n导出日期：${localDate()}\n\n` + messages.map(message => `## ${message.classList.contains('user') ? '你' : 'FinSight AI'}\n\n${message.dataset.raw || message.querySelector('.message-body').textContent}\n\n${message.querySelector('.message-error') ? '> ' + message.querySelector('.message-error').textContent + '\n\n' : ''}`).join('');
        downloadText(content,`${state.stock?.name || 'FinSight'}_研究对话_${localDate()}.md`);
    }

    document.addEventListener('click', event => {
        const nav = event.target.closest('[data-view]');
        if (nav) showView(nav.dataset.view);
        const report = event.target.closest('[data-open-report]');
        if (report) openReport(report.dataset.openReport);
        const favorite = event.target.closest('[data-favorite]');
        if (favorite) toggleFavorite(favorite.dataset.favorite);
        const stock = event.target.closest('.search-result');
        if (stock) selectStock({code:stock.dataset.code, name:stock.dataset.name});
        const watch = event.target.closest('[data-watch-stock]');
        if (watch) {
            // 关注列表存完整代码（600519.SH），接口回的是 6 位纯码，两种都要能对上
            const raw = String(watch.dataset.watchStock || '');
            const bare = raw.split('.')[0];
            const hit = state.watch.find(stock => stock.code === raw || String(stock.code).split('.')[0] === bare);
            if (hit) selectStock(hit);
            else selectStock({code: raw, name: watch.dataset.watchName || raw});
        }
        const remove = event.target.closest('[data-remove-watch]');
        if (remove) {state.watch = state.watch.filter(stock => stock.code !== remove.dataset.removeWatch); write('watch',state.watch); renderWatchlist(); loadWatchUpdates();}
        const deleteButton = event.target.closest('[data-delete-report]');
        if (deleteButton) deleteReport(deleteButton.dataset.deleteReport, deleteButton.dataset.stockName);
        const assistantTab = event.target.closest('[data-assistant-tab]');
        if (assistantTab) {
            $('chatPanel').classList.toggle('hidden', assistantTab.dataset.assistantTab !== 'chat');
            $('notesPanel').classList.toggle('hidden', assistantTab.dataset.assistantTab !== 'notes');
            document.querySelectorAll('[data-assistant-tab]').forEach(button => {button.classList.toggle('active', button === assistantTab); button.setAttribute('aria-pressed', String(button === assistantTab));});
            if (assistantTab.dataset.assistantTab === 'chat') {resizeComposer(); if (followChat) scrollChatToLatest();}
        }
        const suggestion = event.target.closest('[data-question]');
        if (suggestion && state.report) {$('questionInput').value = suggestion.dataset.question; resizeComposer(); $('questionInput').focus();}
        if (!event.target.closest('.search-wrap')) {$('searchResults').classList.add('hidden'); $('stockSearch').setAttribute('aria-expanded','false');}
        const range = event.target.closest('[data-range]');
        if (range) {state.range = Number(range.dataset.range); document.querySelectorAll('[data-range]').forEach(button => {button.classList.toggle('active',button === range); button.setAttribute('aria-pressed', String(button === range));}); renderChart();}
        const peer = event.target.closest('[data-peer-add]');
        if (peer) addPeer({code:peer.dataset.peerAdd,name:peer.dataset.name});
        const removePeer = event.target.closest('[data-remove-peer]');
        if (removePeer) {const code = removePeer.dataset.removePeer; state.peers = state.peers.filter(stock => stock.code !== code); peerSnapshots.delete(code); write('peers',state.peers); renderPeerComparison(); renderPeerQuickPicks();}
        const peerRangeButton = event.target.closest('[data-peer-range]');
        if (peerRangeButton) {peerRange = Number(peerRangeButton.dataset.peerRange); document.querySelectorAll('[data-peer-range]').forEach(button => {button.classList.toggle('active',button === peerRangeButton); button.setAttribute('aria-pressed', String(button === peerRangeButton));}); renderPeerComparison();}
        if (!event.target.closest('.tool-stock-search')) closePeerSearch();
    });

    document.addEventListener('change', event => {
        if (event.target.matches('[data-compare]')) {
            const filename = event.target.dataset.compare;
            if (event.target.checked && state.compare.size >= 2) {event.target.checked = false; toast('一次对照两份报告，请先取消一个选择。'); return;}
            if (event.target.checked) state.compare.add(filename); else state.compare.delete(filename);
            renderLibrary();
        }
    });
    $('stockSearch').addEventListener('input', () => {
        clearTimeout(searchTimer);
        if ($('stockSearch').value.trim()) renderSearchResults([], '正在寻找你的研究标的...');
        else showSearchSuggestions();
        searchTimer = setTimeout(searchStocks,280);
    });
    $('stockSearch').addEventListener('focus', () => {if (!$('stockSearch').value) showSearchSuggestions();});
    $('stockSearch').addEventListener('keydown', event => {if (event.key === 'ArrowDown') {event.preventDefault(); $('searchResults').querySelector('button')?.focus();} if (event.key === 'Enter') {event.preventDefault(); $('searchResults').querySelector('button')?.click();}});
    $('searchResults').addEventListener('keydown', event => {const buttons = [...$('searchResults').querySelectorAll('button')]; const index = buttons.indexOf(document.activeElement); if (event.key === 'ArrowDown') {event.preventDefault(); buttons[Math.min(index+1,buttons.length-1)]?.focus();} if (event.key === 'ArrowUp') {event.preventDefault(); if (index<=0) $('stockSearch').focus(); else buttons[index-1].focus();}});
    $('startResearch').onclick = startResearch;
    for (const id of ['changeStock','addWatch']) $(id).onclick = focusSearch;
    $('watchButton').onclick = toggleWatch;
    $('generateButton').onclick = () => generateReport();
    $('regenerateButton').onclick = () => generateReport(true);
    $('cancelGeneration').onclick = () => stopGeneration();
    $('toggleStream').onclick = () => {
        const body = $('generationStreamBody');
        const collapsed = body.classList.toggle('collapsed');
        $('toggleStream').textContent = collapsed ? '展开' : '收起';
        if (!collapsed) body.scrollTop = body.scrollHeight;
    };
    $('backHome').onclick = () => showView('home');
    $('backLibrary').onclick = () => showView('library');
    $('librarySearch').oninput = renderLibrary;
    $('libraryType').onchange = renderLibrary;
    $('librarySort').onchange = renderLibrary;
    $('favoriteReport').onclick = () => toggleFavorite(state.report?.filename);
    $('clearCompare').onclick = () => {state.compare.clear(); renderLibrary();};
    $('compareButton').onclick = compareReports;
    $('refreshSnapshot').onclick = () => loadSnapshot(true);
    $('copyReport').onclick = () => copyText(state.markdown);
    $('downloadReport').onclick = downloadReport;
    $('printReport').onclick = () => {if (state.markdown) window.print(); else toast('报告完成后即可打印。');};
    $('fontButton').onclick = () => {const current = parseInt(document.documentElement.style.getPropertyValue('--report-font')) || 16; const next = current >= 20 ? 16 : Math.min(20,current+2); document.documentElement.style.setProperty('--report-font',next+'px'); write('font',next); toast(`报告字号已调整为 ${next}px。`);};
    $('focusButton').onclick = () => {const enabled = document.body.classList.toggle('focus-mode'); $('focusButton').innerHTML = icon('expand') + (enabled ? ' 返回工作台视图' : ' 专注阅读');};
    // details/summary 的展开状态：原生不向辅助技术暴露 aria-expanded，显式同步
    $('tocPanel').addEventListener('toggle', () => {
        $('tocPanel').querySelector('summary')?.setAttribute('aria-expanded', String($('tocPanel').open));
    });
    $('methodButton').onclick = () => $('methodDialog').showModal();
    $('closeMethod').onclick = () => $('methodDialog').close();
    $('methodDialog').addEventListener('click', event => {if (event.target === $('methodDialog')) {const rect = event.target.getBoundingClientRect(); if (event.clientX<rect.left || event.clientX>rect.right || event.clientY<rect.top || event.clientY>rect.bottom) event.target.close();}});
    $('questionForm').onsubmit = submitQuestion;
    $('stopAnswer').onclick = () => state.answer?.abort();
    $('clearChat').onclick = () => {resetChat(); toast('当前对话已清空。');};
    $('chatMessages').addEventListener('scroll', updateChatPosition, {passive:true});
    $('jumpToLatest').onclick = scrollChatToLatest;
    $('questionInput').addEventListener('input', resizeComposer);
    window.addEventListener('resize', () => {const following = followChat; fitAssistant(); resizeComposer(); if (following) scrollChatToLatest();});
    window.addEventListener('scroll', fitAssistant, {passive:true});
    $('expandChat').onclick = () => {
        if ($('chatDialog').open) return $('chatDialog').close();
        $('chatDialog').appendChild($('chatPanel'));
        document.body.classList.add('chat-dialog-open');
        $('chatDialog').showModal();
        $('expandChat').innerHTML = icon('close');
        $('expandChat').title = '返回侧边对话';
        $('expandChat').setAttribute('aria-label', '返回侧边对话');
        resizeComposer();
        if (followChat) scrollChatToLatest();
        if (!$('questionInput').disabled) $('questionInput').focus({preventScroll:true});
    };
    $('chatDialog').addEventListener('close', () => {
        document.body.classList.remove('chat-dialog-open');
        $('researchAssistant').appendChild($('chatPanel'));
        $('expandChat').innerHTML = icon('expand');
        $('expandChat').title = '展开宽屏对话';
        $('expandChat').setAttribute('aria-label', '展开宽屏对话');
        resizeComposer();
        fitAssistant();
        if (followChat) scrollChatToLatest();
    });
    $('chatDialog').addEventListener('click', event => {if (event.target === $('chatDialog')) {const rect = event.target.getBoundingClientRect(); if (event.clientX<rect.left || event.clientX>rect.right || event.clientY<rect.top || event.clientY>rect.bottom) event.target.close();}});
    $('questionInput').addEventListener('keydown', event => {if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); submitQuestion();}});
    $('researchNotes').addEventListener('input', () => {const value = $('researchNotes').value; $('noteCount').textContent = `${value.length} / 6000`; const saved = write(noteKey(),value); $('noteStatus').textContent = saved ? '已保存 · 仅在本浏览器可见' : '未能保存，请复制备份';});
    $('peerUseCurrent').onclick = () => {if (state.stock) addPeer(state.stock);};
    $('refreshPeers').onclick = () => state.peers.forEach(stock => loadPeerSnapshot(stock,true));
    $('exportPeers').onclick = exportPeerComparison;
    $('peerSearch').oninput = () => {peerSearchController?.abort(); clearTimeout(peerSearchTimer); renderPeerSearch([],'正在查找公司…'); peerSearchTimer = setTimeout(searchPeers,250);};
    $('peerSearch').onfocus = () => {if (!$('peerSearch').value) renderPeerSearch(knownStocks().slice(0,6),'从已有研究中选择，或搜索其他公司');};
    $('peerSearch').addEventListener('keydown',event => {if (event.key === 'ArrowDown') {event.preventDefault(); $('peerResults').querySelector('button')?.focus();} if (event.key === 'Enter') {event.preventDefault(); $('peerResults').querySelector('button')?.click();} if (event.key === 'Escape') closePeerSearch();});
    $('peerResults').addEventListener('keydown',event => {const buttons = [...$('peerResults').querySelectorAll('button')],index = buttons.indexOf(document.activeElement); if (event.key === 'ArrowDown') {event.preventDefault(); buttons[Math.min(index+1,buttons.length-1)]?.focus();} if (event.key === 'ArrowUp') {event.preventDefault(); if (index <= 0) $('peerSearch').focus(); else buttons[index-1].focus();} if (event.key === 'Escape') {$('peerSearch').focus(); closePeerSearch();}});
    $('findReport').onclick = () => $('reportFindbar').classList.contains('hidden') ? openReportSearch() : closeReportSearch();
    $('reportQuery').oninput = searchReportText;
    $('previousMatch').onclick = () => moveReportMatch(-1);
    $('nextMatch').onclick = () => moveReportMatch(1);
    $('closeReportFind').onclick = () => closeReportSearch();
    $('reportQuery').addEventListener('keydown',event => {if (event.key === 'Enter') {event.preventDefault(); moveReportMatch(event.shiftKey ? -1 : 1);} if (event.key === 'Escape') {event.preventDefault(); closeReportSearch();}});
    $('exportChat').onclick = exportConversation;
    // 筛选按钮组的按下状态（与 .active 同步，供读屏识别当前筛选）
    document.addEventListener('click', event => {
        const filter = event.target.closest('.notice-filter-btn, .timeline-filter-btn');
        if (!filter) return;
        filter.parentElement?.querySelectorAll('.notice-filter-btn, .timeline-filter-btn').forEach(button => {
            button.setAttribute('aria-pressed', String(button === filter));
        });
    }, true);
    document.addEventListener('keydown',event => {if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === 'f' && state.view === 'research' && !$('chatDialog').open) {event.preventDefault(); openReportSearch();}});
    document.addEventListener('keydown', event => {if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {event.preventDefault(); focusSearch();} if (event.key === 'Escape') {$('searchResults').classList.add('hidden'); if (document.body.classList.contains('focus-mode')) $('focusButton').click();} if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && state.view === 'home') {event.preventDefault(); generateReport();}});

    $('headerDate').textContent = new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',weekday:'short',timeZone:'Asia/Shanghai'}).format(new Date());
    // ── 返回当前研究：生成中或已有报告时，在其它页面提供返回入口 ───────────
    function syncBackToResearch() {
        const node = $('backToResearch');
        if (!node) return;
        const hasStock = Boolean(state.stock);
        // 只在非研究页显示，避免和研究页顶部的"返回工作台"重复
        const show = hasStock && state.view !== 'research';
        node.classList.toggle('hidden', !show);
        if (!show) return;
        $('backToResearchLabel').textContent = state.generation ? '正在生成研究' : (state.report ? '返回当前研究' : '继续这项研究');
        $('backToResearchStatus').textContent = state.stock ? state.stock.name : '';
    }

    $('backToResearch').onclick = () => {
        if (!state.stock) return;
        if (state.generation || state.report) showView('research');
        else prepareResearch();
    };

    // 从对照页深入阅读后，要能一键回到并排对照，而不是回报告库重新勾选
    function syncBackToCompare() {
        const node = $('backToCompare');
        if (!node) return;
        const rendered = $('compareDocuments')?.querySelectorAll('.compare-document').length || 0;
        const show = state.view !== 'compare' && state.compare.size === 2 && rendered === 2;
        node.classList.toggle('hidden', !show);
        if (show) $('backToCompareStatus').textContent = `已选 ${state.compare.size} 份`;
    }

    $('backToCompare').onclick = () => showView('compare');

    // ── 页面浮动助手 & 划词提问 ────────────────────────────────────────────

    const PAGE_ASSISTANT_VIEWS = {pulse: '公司动态', health: '公司体检', peers: '公司对比', research: '研究报告'};
    const pageAsk = {history: [], selection: '', busy: false, open: false, view: '', identity: ''};

    // 助手对话绑定在"页面 + 标的"上：换页面或换股票都要清空，否则会引用上一只票的数据
    function pageAskIdentity() {
        return `${pageAsk.view}|${state.stock?.code || ''}`;
    }

    function resetPageAskThread() {
        pageAsk.history = [];
        pageAsk.selection = '';
        hideSelectionAsk?.();
        const box = $('pageAskMessages');
        if (box) box.innerHTML = '<div class="page-ask-welcome">选中页面上的文字可以直接提问，也可以就当前页面的数据追问。</div>';
    }

    function syncPageAssistant(view) {
        pageAsk.view = view;
        const supported = Boolean(PAGE_ASSISTANT_VIEWS[view]);
        const identity = pageAskIdentity();
        if (pageAsk.identity && pageAsk.identity !== identity) resetPageAskThread();
        pageAsk.identity = identity;
        const fab = $('pageAskFab');
        if (!fab) return;
        fab.hidden = !supported;
        fab.tabIndex = supported ? 0 : -1;
        // 让"返回当前研究"按钮避让浮动助手，避免两个悬浮元素重叠
        document.body.classList.toggle('has-page-assistant', supported);
        if (!supported) closePageAsk();
        $('pageAskTitle').textContent = supported ? `${PAGE_ASSISTANT_VIEWS[view]}助手` : '页面助手';
    }

    function closePageAsk() {
        if (!pageAsk.open) return;
        pageAsk.open = false;
        $('pageAskPanel').hidden = true;
        $('pageAskFab')?.setAttribute('aria-expanded', 'false');
        hideSelectionAsk();
        // 焦点若还在面板里或已丢失，归还到浮层按钮，避免落在 body
        const active = document.activeElement;
        if (!active || active === document.body || $('pageAskPanel').contains(active)) {
            $('pageAskFab')?.focus({preventScroll:true});
        }
    }

    function openPageAsk(selection = '') {
        if (!PAGE_ASSISTANT_VIEWS[pageAsk.view]) return;
        pageAsk.open = true;
        $('pageAskPanel').hidden = false;
        $('pageAskFab')?.setAttribute('aria-expanded', 'true');
        if (selection) setPageAskSelection(selection);
        hideSelectionAsk();
        setTimeout(() => $('pageAskInput').focus({preventScroll:true}), 30);
    }

    function setPageAskSelection(text) {
        pageAsk.selection = text.slice(0, 1500);
        $('pageAskSelection').classList.toggle('hidden', !pageAsk.selection);
        $('pageAskSelectionText').textContent = pageAsk.selection;
    }

    function hideSelectionAsk() {
        $('selectionAsk').classList.add('hidden');
    }

    // 根据当前页面拼出可读的数据上下文，避免把整页 HTML 丢给模型
    function pageAssistantContext() {
        const view = pageAsk.view;
        const stockName = state.stock?.name || healthState.stock?.name || pulseStock?.name || '';
        if (view === 'pulse') {
            const notices = (pulseNotices || []).slice(0, 15).map(item => `${item.date} [${item.type}] ${item.title}`);
            const news = (state.pulseNews || []).slice(0, 8).map(item => `${(item.time || '').slice(0, 10)} ${item.title}`);
            const research = (state.pulseResearch || []).slice(0, 10).map(item => `${item.date} ${item.institution} ${item.rating} ${item.title}`);
            return [`公司：${stockName}`, '【公告】', ...notices, '【新闻】', ...news, '【券商研报】', ...research].join('\n');
        }
        if (view === 'health') {
            const data = healthState.data;
            if (!data?.periods?.length) return `公司：${stockName}（暂无财务数据）`;
            const latest = data.periods[data.periods.length - 1];
            const metrics = Object.keys(data.metric_meta || {}).map(key => `${key}：${latest.metrics?.[key] ?? '—'}`);
            return [`公司：${stockName}`, `最新报告期：${formatPeriod(data.latest_period)}`, ...metrics].join('\n');
        }
        if (view === 'peers') {
            const rows = state.peers.map(item => {
                const stats = peerComparison?.series?.find(entry => entry.code === item.code);
                const change = stats ? (stats.closes.at(-1) / stats.closes[0] - 1) * 100 : null;
                return `${item.name}（${item.code}）${stats ? `区间收益 ${change.toFixed(2)}%，最大回撤 ${stats.drawdown.toFixed(2)}%` : '数据未就绪'}`;
            });
            const span = peerComparison?.dates?.length ? `对齐区间：${peerComparison.dates[0]} — ${peerComparison.dates.at(-1)}（${peerComparison.dates.length} 个共同交易日）` : '尚未形成可对齐的区间';
            return ['公司对比：', span, ...rows].join('\n');
        }
        if (view === 'research') {
            const excerpts = (state.markdown || '').slice(0, 3500);
            return [`报告：${stockName} ${state.type}`, `摘要：${$('researchMeta').textContent}`, excerpts].join('\n');
        }
        return '';
    }

    async function askPageAssistant(question) {
        if (pageAsk.busy) return;
        const text = (question || '').trim();
        if (!text) return;
        pageAsk.busy = true;
        $('pageAskSend').disabled = true;
        appendPageAskMessage('user', text);
        $('pageAskInput').value = '';
        const typing = appendPageAskMessage('assistant', '');
        typing.querySelector('.page-ask-body').innerHTML = '<div class="typing-indicator"><i></i><i></i><i></i></div>';
        try {
            const result = await requestJSON('/api/page_assistant', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    page: pageAsk.view,
                    question: text,
                    selection: pageAsk.selection,
                    context: pageAssistantContext(),
                    history: pageAsk.history.slice(-6),
                }),
            });
            typing.querySelector('.page-ask-body').innerHTML = markdownHTML(result.answer || '暂无回答。');
            pageAsk.history.push({role: 'user', content: text}, {role: 'assistant', content: result.answer || ''});
        } catch (error) {
            typing.querySelector('.page-ask-body').innerHTML = `<p class="muted">${esc(error.message)}</p>`;
        } finally {
            pageAsk.busy = false;
            $('pageAskSend').disabled = false;
            $('pageAskMessages').scrollTop = $('pageAskMessages').scrollHeight;
        }
    }

    function appendPageAskMessage(role, content) {
        const node = document.createElement('div');
        node.className = `page-ask-message ${role}`;
        node.innerHTML = `<span class="page-ask-role">${role === 'user' ? '你' : '助手'}</span><div class="page-ask-body">${esc(content)}</div>`;
        $('pageAskMessages').appendChild(node);
        $('pageAskMessages').scrollTop = $('pageAskMessages').scrollHeight;
        return node;
    }

    function currentSelectionText() {
        const selection = window.getSelection();
        if (!selection || selection.isCollapsed) return '';
        const text = selection.toString().replace(/\s+/g, ' ').trim();
        if (text.length < 4) return '';
        const anchor = selection.anchorNode;
        const holder = anchor?.nodeType === 1 ? anchor : anchor?.parentElement;
        const view = holder?.closest('.view');
        if (!view || !PAGE_ASSISTANT_VIEWS[view.id.replace('View', '')]) return '';
        return text;
    }

    function showSelectionAsk() {
        const text = currentSelectionText();
        if (!text) return hideSelectionAsk();
        const rect = window.getSelection().getRangeAt(0).getBoundingClientRect();
        const fab = $('selectionAsk');
        fab.classList.remove('hidden');
        // .selection-ask 目前是 absolute 定位，坐标需叠加页面滚动；若 CSS 改为 fixed 需同步去掉 scrollY
        fab.style.top = `${Math.max(12, rect.top + window.scrollY - 44)}px`;
        fab.style.left = `${Math.max(12, Math.min(rect.left + rect.width / 2 - 46, window.innerWidth - 110))}px`;
        fab.dataset.text = text;
    }

    $('pageAskFab').onclick = () => openPageAsk();
    $('pageAskClose').onclick = closePageAsk;
    $('pageAskClearSelection').onclick = () => setPageAskSelection('');
    $('pageAskForm').onsubmit = event => { event.preventDefault(); askPageAssistant($('pageAskInput').value); };
    $('pageAskInput').addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); askPageAssistant($('pageAskInput').value); }
    });
    $('selectionAsk').onclick = () => {
        const text = $('selectionAsk').dataset.text || '';
        if (text) openPageAsk(text);
    };
    document.addEventListener('mouseup', () => setTimeout(showSelectionAsk, 10));
    document.addEventListener('keyup', event => { if (event.shiftKey || event.key === 'Escape') setTimeout(showSelectionAsk, 10); });
    document.addEventListener('mousedown', event => {
        if (!event.target.closest('#selectionAsk') && !event.target.closest('#pageAskPanel')) hideSelectionAsk();
    });
    // 键盘用户：选中文本后按 Alt+Q 直接提问（划词浮层无法用 Tab 稳定到达；
    // 避开 Alt+A / Alt+F 等浏览器菜单快捷键）
    document.addEventListener('keydown', event => {
        if (event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'q') {
            const text = currentSelectionText();
            if (text) {event.preventDefault(); openPageAsk(text);}
        }
    });

    document.documentElement.style.setProperty('--report-font',Math.max(16,Math.min(20,Number(read('font',16)) || 16))+'px');
    renderWatchlist();
    resetChat();
    loadLibrary();
    loadWatchUpdates();
    $('refreshWatchUpdates').onclick = loadWatchUpdates;
    const pending = read('pending',null);
    if (pending?.taskId && pending.stock?.code && types[pending.type]) {
        selectStock(pending.stock,false);
        selectType(pending.type);
        prepareResearch();
        const controller = new AbortController(); state.generation = controller;
        // 恢复的是已提交的任务，停止等待的文案要说明后台仍在继续
        state.generationTaskId = pending.taskId;
        $('generationPanel').classList.remove('hidden'); $('regenerateButton').disabled = true;
        checkReportStatus(pending,controller);
    }

    // ── Pulse (company news/notices/research) view ──────────────────────────

    let pulseStock = null;
    let pulseNotices = [];
    let pulseActiveFilter = '';
    let timelineFilter = '';
    // 研报与新闻按页展示：列表数据量可能上百条，一次性铺开会很长
    const PULSE_PAGE_SIZE = 10;
    const pulsePage = {news: 0, research: 0};
    // 保存全量数据，翻页时不再请求接口
    let pulseNewsRecords = [];
    let pulseResearchRecords = [];
    let pulseResearchTotal = 0;

    // 每个数据块独立渲染：任一块失败只影响自己，不再连累其他区块。
    function paintFailure(id, message, loading = false) {
        const node = $(id);
        if (!node) return;
        // 仅错误语义需要立即播报；纯空状态交给容器的 polite 区域
        const isError = /无法获取|不可用|暂不可用|失败|出错|请稍后/.test(message);
        const cls = `loading-placeholder${loading ? ' is-loading' : ''}`;
        node.innerHTML = `<div class="${cls}"${isError ? ' role="alert"' : ''}>${esc(message)}</div>`;
    }

    let pulseTimer = null;

    async function loadPulse(stock) {
        if (!stock) {
            pulseStock = null;
            $('pulseTitle').textContent = '公司动态';
            $('pulseSubtitle').textContent = '公告、新闻与机构观点，一起看。';
            $('pulseStamp').textContent = '';
            $('pulseStats').innerHTML = '';
            // 空状态独立成块，保留下面各区块的节点，避免下一次加载时找不到容器
            $('pulseEmpty')?.classList.remove('hidden');
            $('pulseBody')?.classList.add('hidden');
            if (pulseTimer) {clearInterval(pulseTimer); pulseTimer = null;}
            renderPulseEmptyPicks();
            return;
        }
        $('pulseEmpty')?.classList.add('hidden');
        $('pulseBody')?.classList.remove('hidden');
        pulseStock = stock;
        pulseActiveFilter = '';
        pulsePage.news = 0;
        pulsePage.research = 0;
        pulseNewsRecords = [];
        pulseResearchRecords = [];
        $('pulseTitle').textContent = stock.name + ' · 公司动态';
        $('pulseSubtitle').textContent = `${stock.code} · A 股上市公司`;
        $('pulseStats').innerHTML = '';
        $('noticeFilter').innerHTML = '';
        $('pulseAnalysis').innerHTML = '<p class="muted">公告、新闻与研报到位后会自动生成分析。</p>';

        // 每个数据源独立展示抓取进度，先给出正在抓取的提示
        const startedAt = Date.now();
        const pending = [
            {key: 'notices', label: '公司公告', node: 'noticeList', target: '公告'},
            {key: 'news', label: '市场新闻', node: 'newsList', target: '新闻'},
            {key: 'research', label: '券商研报', node: 'researchList', target: '研报'},
        ];
        const stateMap = {};
        const paintProgress = () => {
            const done = Object.values(stateMap).filter(item => item.status !== 'loading');
            const seconds = Math.max(1, Math.round((Date.now() - startedAt) / 1000));
            const rows = pending.map(item => {
                const entry = stateMap[item.key] || {status: 'loading'};
                const mark = entry.status === 'loading' ? `<span class="pulse-loading-dots"><i></i><i></i><i></i></span>`
                    : entry.status === 'done' ? `<span class="pulse-load-ok">${entry.count} 条</span>`
                    : '<span class="pulse-load-fail">失败</span>';
                return `<div class="pulse-load-row ${entry.status}"><span class="pulse-load-name">${item.label}</span>${mark}</div>`;
            }).join('');
            $('pulseStamp').innerHTML = `<span class="pulse-load-card">${rows}<span class="pulse-load-tip">${done.length < pending.length ? `正在抓取数据 · ${seconds}s` : `数据更新于 ${$('pulseStamp').dataset.time || ''}`}</span></span>`;
        };
        for (const item of pending) stateMap[item.key] = {status: 'loading'};
        paintProgress();
        // 每秒刷新计时，让等待过程可见；三个数据源都结束后自动停止
        if (pulseTimer) clearInterval(pulseTimer);
        pulseTimer = setInterval(() => {
            if (Object.values(stateMap).every(item => item.status !== 'loading')) {clearInterval(pulseTimer); pulseTimer = null; return;}
            paintProgress();
        }, 1000);
        paintFailure('ratingPanel', '正在加载评级…', true);

        const q = 'code=' + encodeURIComponent(stock.code) + '&name=' + encodeURIComponent(stock.name);
        const tasks = [
            requestJSON('/api/stock_notices?' + q),
            requestJSON('/api/stock_news?' + q),
            requestJSON('/api/stock_research?code=' + encodeURIComponent(stock.code)),
        ];
        const results = await Promise.allSettled(
            tasks.map((task, index) => task.then(
                value => {
                    const key = pending[index].key;
                    const count = key === 'research' ? (value.total || value.records?.length || 0) : (value.records?.length || 0);
                    stateMap[key] = {status: 'done', count};
                    paintProgress();
                    return value;
                },
                error => {
                    stateMap[pending[index].key] = {status: 'failed'};
                    paintProgress();
                    throw error;
                }
            ))
        );
        const [noticeResult, newsResult, researchResult] = results;

        {
            const notices = noticeResult.status === 'fulfilled' ? (noticeResult.value.records || []) : null;
            const news = newsResult.status === 'fulfilled' ? (newsResult.value.records || []) : null;
            const research = researchResult.status === 'fulfilled' ? researchResult.value : null;

            if (notices) { pulseNotices = notices; renderNotices(notices); }
            else paintFailure('noticeList', '公告暂时无法获取，请稍后重试。');

            if (news) renderNews(news);
            else paintFailure('newsList', '新闻暂时无法获取，请稍后重试。');

            if (research) renderResearch(research.records || [], research.rating_summary || {}, research.total || 0);
            else { paintFailure('ratingPanel', '评级数据暂不可用。'); paintFailure('researchList', '研报暂时无法获取。'); }

            renderTimeline(notices || [], news || [], research?.records || []);
            state.pulseNews = news || [];
            state.pulseResearch = research?.records || [];
            renderPulseStats(notices || [], news || [], research);
            // 用接口返回的真实抓取时间，避免显示成浏览器当前日期
            const stamps = [noticeResult, newsResult, researchResult]
                .filter(item => item.status === 'fulfilled')
                .map(item => item.value?.generated_at)
                .filter(Boolean)
                .sort();
            $('pulseStamp').dataset.time = stamps.length ? String(stamps[stamps.length - 1]) : '未获取到数据';
            if (pulseTimer) {clearInterval(pulseTimer); pulseTimer = null;}
            paintProgress();
            // 数据到位后自动生成一份分析，用户不必手动点击（已有缓存时直接复现）
            if (pulseStock === stock && ((notices && notices.length) || (news && news.length) || (research?.records?.length))) {
                runPulseAnalysis();
            } else if (!notices && !news && !research) {
                $('pulseAnalysis').innerHTML = '<p class="muted">数据未能获取，暂时无法生成分析。可以点击右上角「刷新」重试。</p>';
            }
        }
    }

    function renderTimeline(notices, news, research) {
        const items = [
            ...notices.map(r => ({date: r.date, kind: 'notice', kindLabel: r.type || '公告', title: r.title, url: r.url, meta: ''})),
            ...news.map(r => ({date: (r.time || '').slice(0, 10), kind: 'news', kindLabel: '新闻', title: r.title, url: r.url, meta: r.source || ''})),
            ...research.map(r => ({date: r.date, kind: 'research', kindLabel: '研报', title: r.title, url: r.url, meta: [r.institution, r.rating].filter(Boolean).join(' · ')})),
        ].filter(item => item.date && item.title).sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));

        if (!items.length) { paintFailure('timelineList', '暂无可用的事件记录。'); $('timelineFilter').innerHTML = ''; return; }
        $('timelineFilter').innerHTML = [['', '全部'], ['notice', '公告'], ['news', '新闻'], ['research', '研报']].map(([key, label]) =>
            `<button class="timeline-filter-btn${key === timelineFilter ? ' active' : ''}" data-tf="${key}" aria-pressed="${key === timelineFilter}" aria-label="筛选：${label}">${label}</button>`
        ).join('');
        const filtered = timelineFilter ? items.filter(item => item.kind === timelineFilter) : items;
        if (!filtered.length) { paintFailure('timelineList', '该类型暂无事件。'); return; }
        $('timelineList').innerHTML = filtered.slice(0, 40).map(item =>
            `<div class="timeline-item ${esc(item.kind)}"><span class="timeline-date">${esc(item.date)}</span><span class="timeline-dot"></span><div class="timeline-body"><div class="timeline-meta"><span class="timeline-kind">${esc(item.kindLabel)}</span>${item.meta ? `<span class="timeline-extra">${esc(item.meta)}</span>` : ''}</div><a class="timeline-title" href="${esc(item.url)}" target="_blank" rel="noopener">${esc(item.title)}</a></div></div>`
        ).join('');
    }

    function renderPulseStats(notices, news, research) {
        const recentNotices = notices.filter(r => (r.date || '') >= recentCutoff(90)).length;
        const olderNotices = notices.filter(r => (r.date || '') < recentCutoff(90)).length;
        const ratingSum = research?.rating_summary || {};
        const ratingTotal = Object.values(ratingSum).reduce((sum, n) => sum + n, 0);
        const bullish = (ratingSum['买入'] || 0) + (ratingSum['增持'] || 0);
        const ratio = ratingTotal ? Math.round(bullish / ratingTotal * 100) : null;

        // 每个数字都给一句"这意味着什么"，避免只看到孤立的数字
        const noticeHint = notices.length
            ? (recentNotices > olderNotices ? '近三个月比之前更活跃' : recentNotices ? '公告节奏平稳' : '近三个月暂无公告')
            : '暂未获取到公告';
        const newsHint = news.length ? `最近一条 ${(news[0]?.time || '').slice(5, 10) || '—'}` : '暂未获取到新闻';
        const researchHint = research?.total
            ? `覆盖 ${new Set((research.records || []).map(r => r.institution)).size} 家机构`
            : '暂未获取到研报';
        const ratingHint = ratio === null ? '暂无极评级'
            : ratio >= 70 ? '机构态度偏积极' : ratio >= 40 ? '机构态度分化' : '机构态度偏谨慎';

        const items = [
            {label: '近 90 天公告', value: notices.length ? String(recentNotices) : '—', unit: '条', hint: noticeHint, tone: 'mint', icon: 'file'},
            {label: '近期新闻', value: news.length ? String(news.length) : '—', unit: '条', hint: newsHint, tone: 'blue', icon: 'globe'},
            {label: '券商研报', value: research?.total ? String(research.total) : '—', unit: '篇', hint: researchHint, tone: 'sand', icon: 'chart'},
            {label: '看多评级', value: ratio === null ? '—' : String(ratio), unit: '%', hint: ratingHint, tone: 'lavender', icon: 'spark'},
        ];
        $('pulseStats').innerHTML = items.map(item => `
            <div class="pulse-stat">
                <span class="pulse-stat-icon ${item.tone}">${icon(item.icon)}</span>
                <div class="pulse-stat-copy">
                    <span class="pulse-stat-label">${item.label}</span>
                    <strong>${item.value}<em>${item.unit}</em></strong>
                    <small>${esc(item.hint)}</small>
                </div>
            </div>`).join('');
    }

    // 公告类型按语义分组，用左侧色带区分，扫读时不用逐条读类型
    function noticeKind(type) {
        const text = String(type || '');
        if (/分红|权益|派息|回购/.test(text)) return {key: 'return'};
        if (/业绩|财报|预告|快报/.test(text)) return {key: 'result'};
        if (/股东|增持|减持|股权|控制权|收购|重大/.test(text)) return {key: 'event'};
        if (/关联|担保|诉讼|风险|问询/.test(text)) return {key: 'risk'};
        return {key: 'other'};
    }

    // 把日期换算成"3 天前"，比绝对日期更容易判断新旧
    function relativeDay(date) {
        if (!date || !/^\d{4}-\d{2}-\d{2}/.test(date)) return '';
        const then = new Date(date.slice(0, 10) + 'T00:00:00');
        const days = Math.floor((Date.now() - then.getTime()) / 86400000);
        if (!Number.isFinite(days) || days < 0) return '';
        if (days === 0) return '今天';
        if (days === 1) return '昨天';
        if (days < 7) return days + ' 天前';
        if (days < 30) return Math.floor(days / 7) + ' 周前';
        if (days < 365) return Math.floor(days / 30) + ' 个月前';
        return Math.floor(days / 365) + ' 年前';
    }

    function recentCutoff(days) {
        const date = new Date(Date.now() - days * 86400000);
        return date.toISOString().slice(0, 10);
    }

    function renderNotices(records) {
        const types = [...new Set(records.map(r => r.type).filter(Boolean))].slice(0, 8);
        $('noticeFilter').innerHTML = ['', ...types].map(t =>
            `<button class="notice-filter-btn${t === pulseActiveFilter ? ' active' : ''}" data-nf="${esc(t)}" aria-pressed="${t === pulseActiveFilter}" aria-label="筛选：${esc(t || '全部')}">${t || '全部'}</button>`
        ).join('');
        const filtered = pulseActiveFilter ? records.filter(r => r.type === pulseActiveFilter) : records;
        if (!filtered.length) {
            paintFailure('noticeList', records.length ? '该类型下暂无公告。' : '暂无公告。');
            return;
        }
        $('noticeList').innerHTML = filtered.slice(0, 60).map(r => {
            const kind = noticeKind(r.type);
            return `<div class="notice-item kind-${kind.key}">
                <span class="notice-rail" aria-hidden="true"></span>
                <div class="notice-body">
                    <div class="notice-meta"><span class="notice-type">${esc(r.type || '其他')}</span><span class="notice-date">${esc(r.date)}<em>${relativeDay(r.date)}</em></span></div>
                    <a class="notice-title" href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a>
                </div>
            </div>`;
        }).join('');
    }

    // 生成一页数据 + 页码条；kind 用于事件委托区分列表
    function pagedItems(list, kind) {
        const total = list.length;
        const pages = Math.max(1, Math.ceil(total / PULSE_PAGE_SIZE));
        const current = Math.min(Math.max(0, pulsePage[kind]), pages - 1);
        pulsePage[kind] = current;
        const slice = list.slice(current * PULSE_PAGE_SIZE, (current + 1) * PULSE_PAGE_SIZE);
        return {slice, total, pages, current};
    }

    function pagerHTML(kind, {total, pages, current}) {
        if (total <= PULSE_PAGE_SIZE) return '';
        // 页码最多显示 7 个，中间用省略号
        const nums = [];
        const push = n => { if (!nums.includes(n)) nums.push(n); };
        push(0);
        for (let i = current - 1; i <= current + 1; i += 1) if (i > 0 && i < pages - 1) push(i);
        push(pages - 1);
        nums.sort((a, b) => a - b);
        const buttons = [];
        let prev = -1;
        for (const n of nums) {
            if (prev >= 0 && n - prev > 1) buttons.push('<button type="button" disabled aria-hidden="true">…</button>');
            buttons.push(`<button type="button" class="${n === current ? 'current' : ''}" data-list-page="${kind}" data-page="${n}" aria-label="第 ${n + 1} 页"${n === current ? ' aria-current="page"' : ''}>${n + 1}</button>`);
            prev = n;
        }
        const from = current * PULSE_PAGE_SIZE + 1;
        const to = Math.min(total, (current + 1) * PULSE_PAGE_SIZE);
        return `<div class="list-pager"><span class="list-pager-info">第 ${from}–${to} 条，共 ${total} 条</span>` +
            `<span class="list-pager-buttons"><button type="button" data-list-page="${kind}" data-page="${current - 1}" ${current === 0 ? 'disabled' : ''} aria-label="上一页">上一页</button>${buttons.join('')}<button type="button" data-list-page="${kind}" data-page="${current + 1}" ${current >= pages - 1 ? 'disabled' : ''} aria-label="下一页">下一页</button></span></div>`;
    }

    function renderNews(records) {
        if (!records.length) { paintFailure('newsList', '暂无近期新闻。'); return; }
        pulseNewsRecords = records;
        const page = pagedItems(records, 'news');
        $('newsList').innerHTML = page.slice.map(r =>
            `<div class="news-item">
                <div class="news-meta"><span class="news-source">${esc(r.source || '公开资讯')}</span><span class="news-time">${esc((r.time||'').slice(0,10))}<em>${relativeDay((r.time || '').slice(0, 10))}</em></span></div>
                <a class="news-title" href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)}</a>
                ${r.summary ? `<p class="news-summary">${esc(r.summary)}</p>` : ''}
            </div>`
        ).join('') + pagerHTML('news', page);
    }

    function renderResearch(records, ratingSum, total) {
        const order = ['买入','增持','持有','中性','减持'];
        const colors = {'买入':'#4f8a63','增持':'#7fa877','持有':'#c0a45f','中性':'#9c8f7a','减持':'#c07a68'};
        const sum = order.reduce((acc, key) => acc + (ratingSum[key] || 0), 0);
        if (sum) {
            $('ratingPanel').innerHTML = `<div class="rating-bar">${order.filter(k => ratingSum[k]).map(k => {
                const pct = Math.round(ratingSum[k] / sum * 100);
                // 窄分段放不下数字，文字会溢出被裁掉；只在占比够宽时显示
                return `<span class="${pct >= 12 ? '' : 'is-narrow'}" style="flex:${ratingSum[k]};background:${colors[k]}" title="${k} ${ratingSum[k]} 家 · ${pct}%">${pct >= 12 ? pct + '%' : ''}</span>`;
            }).join('')}</div><div class="rating-legend">${order.filter(k => ratingSum[k]).map(k =>
                `<span><i style="background:${colors[k]}"></i>${k} <b>${ratingSum[k]}</b> <em>${Math.round(ratingSum[k] / sum * 100)}%</em></span>`
            ).join('')}</div>`;
        } else {
            paintFailure('ratingPanel', '暂无极机构评级。');
        }
        if (!records.length) { paintFailure('researchList', '暂无研报数据。'); return; }
        pulseResearchRecords = records;
        pulseResearchTotal = total || records.length;
        const page = pagedItems(records, 'research');
        $('researchList').innerHTML = page.slice.map(r => {
            const ratingCls = {'买入':'rating-buy','增持':'rating-add','持有':'rating-hold'}[r.rating] || '';
            return `<div class="research-item"><div class="research-meta"><span class="research-inst">${esc(r.institution)}</span><span class="research-date">${esc(r.date)}</span>${r.rating ? `<span class="research-rating ${ratingCls}">${esc(r.rating)}</span>` : ''}</div><a class="research-title" href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title)} ${icon('arrow')}</a></div>`;
        }).join('') + pagerHTML('research', page);
    }

    // 分析结果按标的缓存 15 分钟：来回切页面不必每次重等 30–90 秒
    const pulseAnalysisCache = new Map();
    let pulseAnalysisController = null;

    async function runPulseAnalysis(reuse = true, force = false) {
        if (!pulseStock) return toast('请先选择一只股票。');
        const stock = pulseStock;
        const cacheKey = String(stock.code).split('.')[0];
        const cached = pulseAnalysisCache.get(cacheKey);
        if (!force && cached && Date.now() - cached.at < 15 * 60 * 1000) {
            $('pulseAnalysis').innerHTML = markdownHTML(cached.text);
            $('runAnalysis').disabled = false;
            return;
        }
        if (pulseAnalysisController) pulseAnalysisController.abort();
        const controller = new AbortController();
        pulseAnalysisController = controller;
        // 60 秒仍无结果就主动断开，给一个可点的重试，而不是无限转圈
        let timedOut = false;
        const timer = setTimeout(() => {timedOut = true; controller.abort();}, 60000);
        const startedAt = Date.now();
        $('pulseAnalysis').innerHTML = '<div class="pulse-analysis-progress"><div class="typing-indicator"><i></i><i></i><i></i></div><span id="pulseAnalysisWait">正在阅读公告、新闻与机构观点…</span></div>';
        $('runAnalysis').disabled = true;
        const ticker = setInterval(() => {
            const node = $('pulseAnalysisWait');
            if (node) node.textContent = `正在阅读公告、新闻与机构观点… 已等待 ${Math.round((Date.now() - startedAt) / 1000)}s`;
        }, 1000);
        try {
            // 优先复用页面已加载的数据，避免重复请求拉长等待
            let noticesData = {records: pulseNotices || []};
            let newsData = {records: state.pulseNews || []};
            let researchData = {records: state.pulseResearch || []};
            if (!reuse || !noticesData.records.length && !newsData.records.length && !researchData.records.length) {
                const q = 'code=' + encodeURIComponent(pulseStock.code) + '&name=' + encodeURIComponent(pulseStock.name);
                [noticesData, newsData, researchData] = await Promise.all([
                    requestJSON('/api/stock_notices?' + q).catch(() => ({records: []})),
                    requestJSON('/api/stock_news?' + q).catch(() => ({records: []})),
                    requestJSON('/api/stock_research?code=' + encodeURIComponent(pulseStock.code)).catch(() => ({records: []})),
                ]);
            }
            const result = await requestJSON('/api/news_analysis', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                signal: controller.signal,
                body: JSON.stringify({
                    stock_name: stock.name,
                    notices: (noticesData.records || []).slice(0, 30),
                    news: (newsData.records || []).slice(0, 12),
                    research: (researchData.records || []).slice(0, 20),
                }),
            });
            // 切到另一只票时旧请求可能才返回，不能覆盖当前分析
            if (pulseStock !== stock) return;
            const text = result.analysis || '分析暂不可用。';
            pulseAnalysisCache.set(cacheKey, {text, at: Date.now()});
            $('pulseAnalysis').innerHTML = markdownHTML(text);
        } catch(err) {
            if (pulseStock !== stock) return;
            const message = timedOut ? '分析生成超时，可以点击「生成分析」重试。' : (err.name === 'AbortError' ? '' : err.message);
            if (message) $('pulseAnalysis').innerHTML = `<p class="muted">${esc(message)}</p>`;
        } finally {
            clearInterval(ticker);
            clearTimeout(timer);
            if (pulseAnalysisController === controller) pulseAnalysisController = null;
            if (pulseStock === stock) $('runAnalysis').disabled = false;
        }
    }

    $('refreshPulse').onclick = () => { if (pulseStock) loadPulse(pulseStock); else toast('请先选择一只股票。'); };
    $('runAnalysis').onclick = () => runPulseAnalysis(true, true);

    document.addEventListener('click', e => {
        const nf = e.target.closest('[data-nf]');
        if (nf && $('pulseView') && !$('pulseView').classList.contains('hidden')) {
            pulseActiveFilter = nf.dataset.nf;
            renderNotices(pulseNotices);
        }
        const tf = e.target.closest('[data-tf]');
        if (tf && $('pulseView') && !$('pulseView').classList.contains('hidden')) {
            timelineFilter = tf.dataset.tf;
            renderTimeline(pulseNotices,
                (state.pulseNews || []),
                (state.pulseResearch || []));
        }
    });

    // ── 关注标的动态 ───────────────────────────────────────────────────────

    async function loadWatchUpdates() {
        const node = $('watchUpdates');
        if (!node) return;
        if (!state.watch.length) {
            node.innerHTML = '<div class="loading-placeholder">添加关注后，这里会显示近 30 天的公司公告。</div>';
            return;
        }
        const startedAt = Date.now();
        const paintWait = () => {
            const seconds = Math.round((Date.now() - startedAt) / 1000);
            node.innerHTML = `<div class="loading-placeholder is-loading">正在检查 ${state.watch.length} 只关注标的的公告 · ${seconds}s</div>`;
        };
        paintWait();
        const ticker = setInterval(paintWait, 1000);
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        const codes = state.watch.map(stock => stock.code.split('.')[0]).join(',');
        const names = state.watch.map(stock => stock.name).join(',');
        try {
            const data = await requestJSON(`/api/watch_updates?codes=${encodeURIComponent(codes)}&names=${encodeURIComponent(names)}`, {signal: controller.signal});
            const rows = data.updates || [];
            if (!rows.length) { node.innerHTML = '<div class="loading-placeholder">暂无更新。</div>'; return; }
            node.innerHTML = rows.map(row => `
                <div class="watch-update-item">
                    <div class="watch-update-head"><button class="watch-update-name" data-watch-stock="${esc(row.code)}" data-watch-name="${esc(row.name || '')}">${esc(row.name || row.code)}</button>
                        <span class="watch-update-count ${row.recent_count ? 'active' : ''}${row.error ? ' failed' : ''}">${row.error ? '获取失败' : (row.recent_count ? row.recent_count + ' 条' : '无更新')}</span></div>
                    ${row.latest ? `<a class="watch-update-title" href="${esc(row.latest.url)}" target="_blank" rel="noopener">${esc(row.latest.title)}</a><span class="watch-update-date">${esc(row.latest.date)}</span>` : ''}
                </div>`).join('');
        } catch (error) {
            const message = error.name === 'AbortError' ? '检查超时，可能网络较慢，请稍后刷新。' : error.message;
            node.innerHTML = `<div class="loading-placeholder">${esc(message)}</div><button type="button" class="text-button health-retry" id="retryWatchUpdates">重新检查</button>`;
            $('retryWatchUpdates')?.addEventListener('click', loadWatchUpdates);
        } finally {
            clearInterval(ticker);
            clearTimeout(timeout);
        }
    }

    // ── Health (公司体检) view ──────────────────────────────────────────────

    const healthState = {data: null, stock: null, range: 12, peerCodes: read('healthPeers', []), scores: [], average: null, peerSeries: []};
    if (!Array.isArray(healthState.peerCodes)) healthState.peerCodes = [];

    // 每个指标单独的评分区间：good 满分线，bad 零分线，inverse 表示越低越好
    const DIMENSION_RULES = {
        '成长能力': [
            {metric: '营业总收入增长率', good: 25, bad: -10},
            {metric: '归属母公司净利润增长率', good: 25, bad: -10},
        ],
        '盈利能力': [
            {metric: '毛利率', good: 50, bad: 8},
            {metric: '销售净利率', good: 25, bad: 2},
            {metric: '净资产收益率(ROE)', good: 20, bad: 3},
        ],
        '营运效率': [
            {metric: '总资产周转率', good: 1.2, bad: 0.2},
            {metric: '存货周转率', good: 6, bad: 0.5},
        ],
        '偿债能力': [
            {metric: '资产负债率', good: 35, bad: 80, inverse: true},
            {metric: '流动比率', good: 2.2, bad: 0.8},
        ],
        '现金流质量': [
            // 现金含量：经营现金流 / 归母净利润，1 附近为健康
            {metric: '经营活动净现金/归属母公司的净利润', good: 1.2, bad: 0.2},
        ],
    };

    function loadHealth(stock, force = false) {
        if (!stock) {
            $('healthTitle').textContent = '公司体检';
            $('healthSubtitle').textContent = '用连续报告期的财务指标，看经营质量的真实变化。';
            $('healthPeriod').textContent = '';
            // 只切换空状态，绝不替换 healthBody，否则会删掉下面的图表与表格节点
            $('healthEmpty').classList.remove('hidden');
            $('healthBody').classList.add('hidden');
            renderHealthEmptyPicks();
            return;
        }
        $('healthEmpty').classList.add('hidden');
        $('healthBody').classList.remove('hidden');
        healthState.stock = stock;
        if (!healthState.data || healthState.data.stock_code !== stock.code || force) {
            $('healthTitle').textContent = stock.name + ' · 公司体检';
            $('healthSubtitle').textContent = '用连续报告期的财务指标，看经营质量的真实变化。';
            $('healthPeriod').textContent = '正在抓取';
            $('healthScores').innerHTML = '<div class="loading-placeholder is-loading">正在计算五维评分…</div>';
            $('healthTrend').innerHTML = '<div class="loading-placeholder is-loading">正在加载趋势…</div>';
            $('healthPeers').innerHTML = '';
            $('healthTableHead').innerHTML = '';
            $('healthTableBody').innerHTML = '<tr><td class="table-empty">正在加载指标…</td></tr>';

            requestJSON('/api/financial_timeline?code=' + encodeURIComponent(stock.code) + (force ? '&refresh=1' : ''))
                .then(data => {
                    healthState.data = data;
                    if (!data.periods || !data.periods.length) {
                        $('healthPeriod').textContent = '暂无数据';
                        $('healthScores').innerHTML = '<div class="loading-placeholder">该标的暂无可用的财务报告期数据。</div>';
                        $('healthTrend').innerHTML = '';
                        $('healthTableBody').innerHTML = '<tr><td class="table-empty">暂无指标数据。</td></tr>';
                        return;
                    }
                    $('healthPeriod').textContent = '最新报告期 ' + formatPeriod(data.latest_period);
                    renderHealthScores(data);
                    renderHealthTrend(data);
                    renderHealthTable(data);
                    loadHealthPeers(stock);
                })
                .catch(err => {
                    $('healthPeriod').textContent = '加载失败';
                    paintFailure('healthScores', err.message);
                    $('healthTrend').innerHTML = '<div class="loading-placeholder">趋势图未能加载。</div>';
                    $('healthTableHead').innerHTML = '';
                    $('healthTableBody').innerHTML = '<tr><td class="table-empty">指标数据未能加载。</td></tr>';
                    if (!$('healthRetry')) {
                        const retry = document.createElement('button');
                        retry.id = 'healthRetry';
                        retry.type = 'button';
                        retry.className = 'text-button health-retry';
                        retry.textContent = '重新加载';
                        retry.onclick = () => {retry.remove(); loadHealth(healthState.stock, true);};
                        $('healthScores').appendChild(retry);
                    }
                });
            return;
        }
        renderHealthScores(healthState.data);
        renderHealthTrend(healthState.data);
        renderHealthTable(healthState.data);
        loadHealthPeers(stock);
    }

    function formatPeriod(period) {
        if (!period || period.length !== 8) return period || '—';
        const quarter = {'03': '一季报', '06': '中报', '09': '三季报', '12': '年报'}[period.slice(4, 6)] || period;
        return `${period.slice(0, 4)} ${quarter}`;
    }

    function latestMetric(data, name) {
        const periods = data.periods || [];
        for (let i = periods.length - 1; i >= 0; i -= 1) {
            const value = periods[i].metrics?.[name];
            if (typeof value === 'number' && Number.isFinite(value)) return value;
        }
        return null;
    }

    function scoreMetric(value, rule) {
        if (value === null || value === undefined) return null;
        let score;
        if (rule.inverse) {
            if (value <= rule.good) score = 100;
            else if (value >= rule.bad) score = 0;
            else score = (rule.bad - value) / (rule.bad - rule.good) * 100;
        } else {
            if (value >= rule.good) score = 100;
            else if (value <= rule.bad) score = 0;
            else score = (value - rule.bad) / (rule.good - rule.bad) * 100;
        }
        return Math.max(0, Math.min(100, Math.round(score)));
    }

    // 每个维度的解释：这一项在问什么问题、为什么重要
    const DIMENSION_META = {
        '成长能力': {
            question: '收入和利润还在增长吗？',
            why: '成长决定估值的想象空间。营收与净利连续增长，说明业务在扩张，而不是靠削减成本维持利润。',
        },
        '盈利能力': {
            question: '每一元收入能留下多少利润？',
            why: '毛利率反映产品议价权，净利率反映费用管控，ROE 反映股东资金的回报效率。三者同向走强才是真的赚钱。',
        },
        '营运效率': {
            question: '资产转起来有多快？',
            why: '周转率衡量资产变成收入的速度。周转慢往往意味着存货积压或应收账款回收吃力，会占用大量现金。',
        },
        '偿债能力': {
            question: '收入下滑时扛得住债务吗？',
            why: '资产负债率衡量杠杆水平，流动比率衡量短期偿付能力。杠杆过高会在行业下行时放大风险。',
        },
        '现金流质量': {
            question: '赚到的是真金白银吗？',
            why: '经营现金流与净利润的比值接近或高于 1，说明利润有现金支撑；长期低于 1 要警惕应收账款与存货占用。',
        },
    };

    function scoreTone(score) {
        return score === null ? 'na' : score >= 75 ? 'good' : score >= 50 ? 'mid' : 'weak';
    }

    function scoreLabel(score) {
        return score === null ? '数据不足' : score >= 75 ? '表现稳健' : score >= 50 ? '中等水平' : '需要关注';
    }

    function isTurnover(metric) {
        return metric.includes('周转率');
    }

    function isRatio(metric) {
        return metric.includes('流动比率');
    }

    function metricUnit(metric) {
        if (isTurnover(metric)) return ' 次';
        if (isRatio(metric)) return '';
        return '%';
    }

    // 单个指标的得分解释：实际值、参照线，以及为什么得这个分
    function explainMetric(rule, value) {
        const score = scoreMetric(value, rule);
        if (score === null) {
            return {metric: rule.metric, value: null, score: null, text: '该报告期没有这项数据，暂不参与评分。'};
        }
        const unit = metricUnit(rule.metric);
        const shown = value.toFixed(2) + unit;
        const goodText = rule.good + unit;
        const badText = rule.bad + unit;
        const goodLine = rule.inverse ? '不高于 ' + goodText + ' 视为健康' : '达到 ' + goodText + ' 视为优秀';
        const badLine = rule.inverse ? '超过 ' + badText + ' 视为偏弱' : '低于 ' + badText + ' 视为偏弱';
        const verdict = score >= 75 ? '处在健康区间' : score >= 50 ? '处在中间水平' : '需要留意';
        return {
            metric: rule.metric,
            value: shown,
            score: score,
            text: '最新 ' + shown + '，' + goodLine + '，' + badLine + '。按此口径' + verdict + '，该项得 ' + score + ' 分。',
        };
    }

    function renderHealthScores(data) {
        const cards = Object.entries(DIMENSION_RULES).map(([dimension, rules]) => {
            const details = rules.map(rule => explainMetric(rule, latestMetric(data, rule.metric)));
            const scores = details.map(d => d.score).filter(v => v !== null);
            const score = scores.length ? Math.round(scores.reduce((a, b) => a + b, 0) / scores.length) : null;
            return {dimension, score, details};
        });
        const valid = cards.filter(c => c.score !== null);
        const average = valid.length ? Math.round(valid.reduce((sum, c) => sum + c.score, 0) / valid.length) : null;
        healthState.scores = cards;
        healthState.average = average;

        $('healthScores').innerHTML = cards.map(({dimension, score}) => {
            const meta = DIMENSION_META[dimension] || {};
            return `
            <button type="button" class="health-score-card ${scoreTone(score)}" data-score-dimension="${esc(dimension)}" aria-expanded="false" aria-controls="healthScoreDetail">
                <span class="health-score-label">${esc(dimension)}</span>
                <strong>${score === null ? '—' : score}</strong>
                <div class="health-score-bar"><i style="width:${score === null ? 0 : score}%"></i></div>
                <small class="health-score-verdict">${scoreLabel(score)}</small>
                <span class="health-score-ask">${esc(meta.question || '')}</span>
                <span class="health-score-more">查看依据 ${icon('chevron')}</span>
            </button>`;
        }).join('') + `
            <button type="button" class="health-score-card overall" data-score-dimension="__overall" aria-expanded="false" aria-controls="healthScoreDetail">
                <span class="health-score-label">综合评分</span>
                <strong>${average === null ? '—' : average}</strong>
                <div class="health-score-bar"><i style="width:${average === null ? 0 : average}%"></i></div>
                <small class="health-score-verdict">${valid.length} 个维度有数据</small>
                <span class="health-score-ask">五个维度等权平均</span>
                <span class="health-score-more">查看依据 ${icon('chevron')}</span>
            </button>`;
        renderScoreDetail(null);
    }

    // 展开某个维度的评分依据；再点一次收起
    function renderScoreDetail(dimension) {
        const node = $('healthScoreDetail');
        if (!node) return;
        if (!dimension) {
            node.classList.add('hidden');
            node.innerHTML = '';
            document.querySelectorAll('[data-score-dimension]').forEach(card => {
                card.classList.remove('open');
                card.setAttribute('aria-expanded', 'false');
            });
            return;
        }
        const cards = healthState.scores || [];
        let title, intro, rows, score, note, question = '';
        if (dimension === '__overall') {
            const valid = cards.filter(c => c.score !== null);
            title = '综合评分';
            score = healthState.average;
            intro = '五个维度等权平均。只有拿到数据的维度参与计算，缺数据不会拉低分数，但也不代表那一项健康。';
            rows = valid.map(c => ({
                metric: c.dimension,
                value: c.score + ' 分',
                score: c.score,
                text: DIMENSION_META[c.dimension] ? DIMENSION_META[c.dimension].why : '',
            }));
            const missing = cards.filter(c => c.score === null).map(c => c.dimension);
            note = '参与计算：' + (valid.map(c => c.dimension).join('、') || '暂无') + '。'
                + (missing.length ? '缺少数据：' + missing.join('、') + '。' : '');
        } else {
            const card = cards.find(c => c.dimension === dimension);
            if (!card) return;
            title = dimension;
            score = card.score;
            intro = DIMENSION_META[dimension] ? DIMENSION_META[dimension].why : '';
            question = DIMENSION_META[dimension] ? DIMENSION_META[dimension].question : '';
            rows = card.details;
            note = '口径：每个指标先按阈值折算成 0–100 分，再在维度内等权平均。阈值参考行业常见区间，不是监管标准。';
        }
        node.innerHTML = `
            <div class="score-detail-head">
                <div><span class="eyebrow">评分依据</span><h3>${esc(title)}<em class="${scoreTone(score)}">${score === null ? '—' : score} 分</em></h3></div>
                <button type="button" class="icon-button" id="closeScoreDetail" aria-label="收起评分依据">${icon('close')}</button>
            </div>
            ${question ? `<p class="score-detail-question">这一项在看：${esc(question)}</p>` : ''}
            <p class="score-detail-intro">${esc(intro)}</p>
            <div class="score-detail-rows">${rows.map(row => `
                <div class="score-detail-row">
                    <div class="score-detail-name">${esc(row.metric)}<small>${esc(row.value === null ? '数据缺失' : row.value)}</small></div>
                    <div class="score-detail-bar"><i class="${scoreTone(row.score)}" style="width:${row.score === null ? 0 : row.score}%"></i></div>
                    <p class="score-detail-text">${esc(row.text)}</p>
                </div>`).join('')}</div>
            <p class="score-detail-note">${esc(note)}</p>`;
        node.classList.remove('hidden');
        document.querySelectorAll('[data-score-dimension]').forEach(card => {
            const open = card.dataset.scoreDimension === dimension;
            card.classList.toggle('open', open);
            card.setAttribute('aria-expanded', String(open));
        });
        $('closeScoreDetail').onclick = () => renderScoreDetail(null);
    }

    function seriesValues(data, metric) {
        return (data.periods || []).slice(-healthState.range).map(p => ({
            label: p.label,
            value: p.metrics?.[metric],
        }));
    }

    // 营收/净利的报告期数值是年内累计口径，直接连线会在跨年处出现假性断崖。
    // 这里把累计值还原成单季值，只用于趋势展示，不影响指标明细。
    function quarterlySeries(data, metric) {
        const periods = (data.periods || []).slice(-healthState.range);
        const result = [];
        let previousYear = null;
        let previousCumulative = 0;
        for (const period of periods) {
            const cumulative = period.metrics?.[metric];
            const year = period.period?.slice(0, 4);
            if (typeof cumulative !== 'number' || !Number.isFinite(cumulative)) {
                result.push({label: period.label, value: null});
                previousYear = year;
                previousCumulative = 0;
                continue;
            }
            if (year !== previousYear) { previousCumulative = 0; previousYear = year; }
            const single = cumulative - previousCumulative;
            previousCumulative = cumulative;
            result.push({label: period.label, value: single > 0 ? single : cumulative});
        }
        return result;
    }

    const TREND_SPECS = [
        {metric: '营业总收入', label: '营业总收入（单季）', color: '#4f8a63', format: 'money', quarterly: true},
        {metric: '归母净利润', label: '归母净利润（单季）', color: '#7a9d5c', format: 'money', quarterly: true},
        {metric: '毛利率', label: '毛利率', color: '#b08d54', format: 'percent'},
        {metric: '净资产收益率(ROE)', label: 'ROE', color: '#6a7fa0', format: 'percent'},
    ];

    function renderHealthTrend(data) {
        const peers = healthState.peerSeries || [];
        $('healthTrend').innerHTML = TREND_SPECS.map(spec => {
            const series = spec.quarterly ? quarterlySeries(data, spec.metric) : seriesValues(data, spec.metric);
            const valid = series.filter(p => typeof p.value === 'number' && Number.isFinite(p.value));
            const latest = valid.length ? valid[valid.length - 1].value : null;

            // 没有对比标的时保持原来的单序列 sparkline
            if (!peers.length) {
                return `
                <div class="health-mini-chart">
                    <div class="health-mini-head"><span>${spec.label}</span><b>${formatMetric(latest, spec.format)}</b></div>
                    ${sparkline(series, spec.color)}
                </div>`;
            }

            // 有对比标的时，按报告期对齐画多条线，并给出各家最新值
            const others = peers.map(peer => {
                const values = spec.quarterly ? quarterlySeries(peer.data, spec.metric) : seriesValues(peer.data, spec.metric);
                const byLabel = new Map(values.map(point => [point.label, point.value]));
                return {
                    name: peer.stock.name,
                    values: series.map(point => byLabel.has(point.label) ? byLabel.get(point.label) : null),
                };
            });
            const all = [...series.map(p => p.value), ...others.flatMap(o => o.values)]
                .filter(v => typeof v === 'number' && Number.isFinite(v));
            const legend = [{name: healthState.stock.name, color: spec.color, latest, self: true},
                ...others.map((o, index) => {
                    const ok = o.values.filter(v => typeof v === 'number' && Number.isFinite(v));
                    return {name: o.name, color: peerColors[(index + 1) % peerColors.length], latest: ok.length ? ok[ok.length - 1] : null};
                })];
            return `
            <div class="health-mini-chart has-peers">
                <div class="health-mini-head"><span>${spec.label}</span></div>
                ${multiSparkline(series.map(p => p.label), [series.map(p => p.value), ...others.map(o => o.values)], [spec.color, ...others.map((_, i) => peerColors[(i + 1) % peerColors.length])], spec.format)}
                <div class="trend-legend">${legend.map(item =>
                    `<span class="trend-legend-item"><i style="background:${item.color}"></i>${esc(item.name)}<b>${formatMetric(item.latest, spec.format)}</b></span>`
                ).join('')}</div>
            </div>`;
        }).join('');
    }

    // 多序列折线：同一坐标轴、共享最小值与最大值，便于横向比较
    function multiSparkline(labels, seriesList, colors, format) {
        const all = seriesList.flat().filter(v => typeof v === 'number' && Number.isFinite(v));
        if (all.length < 2) return '<div class="chart-empty">数据不足，暂无法绘制趋势</div>';
        const width = 100, height = 40;
        const min = Math.min(...all), max = Math.max(...all);
        const span = max - min || Math.abs(max) || 1;
        const step = labels.length > 1 ? width / (labels.length - 1) : width;
        const lines = seriesList.map((values, index) => {
            const coords = [];
            values.forEach((value, i) => {
                if (typeof value !== 'number' || !Number.isFinite(value)) return;
                const x = i * step;
                const y = height - ((value - min) / span) * (height - 8) - 4;
                coords.push(x.toFixed(1) + ',' + y.toFixed(1));
            });
            if (coords.length < 2) return '';
            return `<polyline points="${coords.join(' ')}" fill="none" stroke="${colors[index]}" stroke-width="${index === 0 ? 2 : 1.4}" stroke-dasharray="${index === 0 ? '' : '3 2'}" vector-effect="non-scaling-stroke" stroke-linejoin="round" opacity="${index === 0 ? 1 : .85}"/>`;
        }).join('');
        return `<svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="多公司趋势对比">
            ${lines}
        </svg><div class="spark-axis"><span>${labels[0]}</span><span>${labels[labels.length - 1]}</span></div>`;
    }

    function latestValueOf(data, metric) {
        const series = seriesValues(data, metric).filter(p => typeof p.value === 'number' && Number.isFinite(p.value));
        return series.length ? series[series.length - 1].value : null;
    }

    function formatMetric(value, format) {
        if (value === null || value === undefined || !Number.isFinite(value)) return '—';
        if (format === 'percent') return value.toFixed(2) + '%';
        const abs = Math.abs(value);
        if (abs >= 1e8) return (value / 1e8).toFixed(2) + ' 亿';
        if (abs >= 1e4) return (value / 1e4).toFixed(2) + ' 万';
        return value.toFixed(2);
    }

    // 轻量 SVG 折线图，避免引入额外图表依赖
    function sparkline(points, color) {
        const values = points.map(p => (typeof p.value === 'number' && Number.isFinite(p.value) ? p.value : null));
        const valid = values.filter(v => v !== null);
        if (valid.length < 2) return '<div class="chart-empty">数据不足，暂无法绘制趋势</div>';
        const width = 100, height = 34;
        const min = Math.min(...valid), max = Math.max(...valid);
        const span = max - min || Math.abs(max) || 1;
        const step = values.length > 1 ? width / (values.length - 1) : width;
        const coords = [];
        values.forEach((value, index) => {
            if (value === null) return;
            const x = index * step;
            const y = height - ((value - min) / span) * (height - 6) - 3;
            coords.push(`${x.toFixed(1)},${y.toFixed(1)}`);
        });
        return `<svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="趋势图">
            <polyline points="${coords.join(' ')}" fill="none" stroke="${color}" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>
        </svg><div class="spark-axis"><span>${points[0].label}</span><span>${points[points.length - 1].label}</span></div>`;
    }

    function renderHealthTable(data) {
        const periods = (data.periods || []).slice(-6);
        const metrics = Object.keys(data.metric_meta || {});
        $('healthTableHead').innerHTML = `<tr><th scope="col">指标</th>${periods.map(p => `<th scope="col">${esc(p.label)}</th>`).join('')}</tr>`;
        $('healthTableBody').innerHTML = metrics.map(metric => {
            const meta = data.metric_meta[metric] || {};
            const cells = periods.map(p => {
                const value = p.metrics?.[metric];
                return `<td>${formatMetric(value, meta.percent ? 'percent' : 'number')}</td>`;
            }).join('');
            return `<tr><td>${esc(metric)}<small class="health-metric-group">${esc(meta.group || '')}</small></td>${cells}</tr>`;
        }).join('') || '<tr><td class="table-empty">暂无指标数据。</td></tr>';
        $('healthSource').textContent = data.generated_at ? `数据更新于 ${data.generated_at}` : '';
    }

    function healthPeerPool(stock) {
        // 可选的对比对象：关注列表、公司对比、报告库中出现过的标的
        const fromReports = state.reports.map(report => ({code: report.stock_code, name: report.stock_name}));
        return [...new Map([...state.watch, ...state.peers, ...fromReports]
            .filter(item => item && item.code && item.name && item.code.split('.')[0] !== stock.code.split('.')[0])
            .map(item => [item.code.split('.')[0], {code: item.code.split('.')[0], name: item.name}])).values()];
    }

    function renderPulseEmptyPicks() {
        const node = $('pulseEmptyPicks');
        if (!node) return;
        const picks = [...new Map([
            ...state.watch,
            ...state.reports.map(report => ({code: report.stock_code, name: report.stock_name})),
        ].filter(item => item && item.name).map(item => [String(item.code).split('.')[0], item])).values()].slice(0, 6);
        if (!picks.length) {
            node.innerHTML = '<span class="health-empty-hint">还没有研究过的公司，先用顶部搜索选一家。</span>';
            return;
        }
        node.innerHTML = '<span class="health-empty-hint">从最近的标的开始：</span>' + picks.map(item =>
            `<button type="button" class="health-empty-pick" data-pulse-pick="${esc(item.code)}" data-name="${esc(item.name)}">${esc(item.name)}</button>`
        ).join('');
    }

    function renderHealthEmptyPicks() {
        const node = $('healthEmptyPicks');
        if (!node) return;
        const picks = [...new Map([
            ...state.watch,
            ...state.reports.map(report => ({code: report.stock_code, name: report.stock_name})),
        ].filter(item => item && item.name).map(item => [String(item.code).split('.')[0], item])).values()].slice(0, 6);
        if (!picks.length) {
            node.innerHTML = '<span class="health-empty-hint">还没有研究过的公司，先用顶部搜索选一家。</span>';
            return;
        }
        node.innerHTML = '<span class="health-empty-hint">从最近的标的开始：</span>' + picks.map(item =>
            `<button type="button" class="health-empty-pick" data-health-pick="${esc(item.code)}" data-name="${esc(item.name)}">${esc(item.name)}</button>`
        ).join('');
    }

    function loadHealthPeers(stock) {
        const pool = healthPeerPool(stock);
        const chosen = healthState.peerCodes
            .map(code => pool.find(item => item.code === code) || {code, name: code})
            .filter(Boolean);
        const available = pool.filter(item => !healthState.peerCodes.includes(item.code));

        const picker = `<div class="health-peer-picker">
            <div class="health-peer-chips">${chosen.length ? chosen.map(item =>
                `<span class="health-peer-chip">${esc(item.name)}<button type="button" data-health-peer-remove="${esc(item.code)}" aria-label="移除对比公司 ${esc(item.name)}" title="移除 ${esc(item.name)}">${icon('close')}</button></span>`
            ).join('') : '<span class="health-peer-empty">还没有选择对比标的</span>'}</div>
            ${available.length ? `<div class="health-peer-add"><label>${icon('plus')}<input id="healthPeerInput" type="search" placeholder="搜索或选择要对比的公司" aria-label="添加对比公司"></label><div class="health-peer-options" id="healthPeerOptions"></div></div>` : ''}
        </div>`;

        if (!chosen.length) {
            $('healthPeers').innerHTML = picker + '<div class="loading-placeholder">选择一家或多家公司，查看关键指标横向对比。</div>';
            bindHealthPeerSearch(available);
            healthState.peerSeries = [];
            if (healthState.data) renderHealthTrend(healthState.data);
            return;
        }
        $('healthPeers').innerHTML = picker + '<div class="loading-placeholder is-loading">正在对比…</div>';
        bindHealthPeerSearch(available);
        Promise.allSettled(chosen.map(item =>
            requestJSON('/api/financial_timeline?code=' + encodeURIComponent(item.code))
                .then(data => ({stock: item, data}))
        )).then(results => {
            const rows = results.filter(r => r.status === 'fulfilled' && r.value.data.periods?.length).map(r => r.value);
            const metrics = ['净资产收益率(ROE)', '毛利率', '资产负债率', '营业总收入增长率'];
            const base = healthState.data;
            const table = `<div class="peer-compare-table">${metrics.map(metric => {
                const entries = [{name: stock.name, value: latestMetric(base, metric), self: true},
                    ...rows.map(r => ({name: r.stock.name, value: latestMetric(r.data, metric)}))];
                const valid = entries.filter(e => e.value !== null);
                const best = valid.length ? valid.reduce((a, b) => (a.value > b.value ? a : b)) : null;
                return `<div class="peer-compare-row"><span class="peer-compare-metric">${esc(metric)}</span><div class="peer-compare-values">${entries.map(e =>
                    `<span class="peer-compare-value${e.self ? ' self' : ''}${best && best.name === e.name ? ' best' : ''}"><small>${esc(e.name)}</small><b>${e.value === null ? '—' : e.value.toFixed(2) + '%'}</b></span>`
                ).join('')}</div></div>`;
            }).join('')}</div>`;
            const missing = rows.length < chosen.length ? '<div class="loading-placeholder">部分标的暂无可用的财务数据。</div>' : '';
            $('healthPeers').innerHTML = picker + table + missing;
            bindHealthPeerSearch(available);
            // 让左侧经营趋势同步叠加这些公司，而不只是右侧多几列
            healthState.peerSeries = rows;
            if (healthState.data) renderHealthTrend(healthState.data);
        });
    }

    function bindHealthPeerSearch(available) {
        const input = $('healthPeerInput');
        const options = $('healthPeerOptions');
        if (!input || !options) return;
        const render = query => {
            const keyword = (query || '').trim().toLowerCase();
            const list = available.filter(item => !keyword || item.name.toLowerCase().includes(keyword) || item.code.includes(keyword)).slice(0, 8);
            options.innerHTML = list.length ? list.map(item =>
                `<button type="button" class="health-peer-option" data-health-peer-add="${esc(item.code)}" data-name="${esc(item.name)}">${esc(item.name)}<small>${esc(item.code)}</small></button>`
            ).join('') : '<p class="health-peer-empty">没有匹配的公司，可先在报告中加入关注。</p>';
        };
        render('');
        input.oninput = () => render(input.value);
        input.onfocus = () => render(input.value);
    }

    function addHealthPeer(code, name) {
        if (healthState.peerCodes.includes(code)) return;
        if (healthState.peerCodes.length >= 5) return toast('最多同时对比五家公司。');
        healthState.peerCodes.push(code);
        write('healthPeers', healthState.peerCodes);
        loadHealthPeers(healthState.stock);
    }

    function removeHealthPeer(code) {
        healthState.peerCodes = healthState.peerCodes.filter(item => item !== code);
        write('healthPeers', healthState.peerCodes);
        loadHealthPeers(healthState.stock);
    }

    $('refreshHealth').onclick = () => { if (healthState.stock) loadHealth(healthState.stock, true); else toast('请先选择一只股票。'); };
    document.addEventListener('click', e => {
        const hrange = e.target.closest('[data-hrange]');
        if (hrange) {
            healthState.range = Number(hrange.dataset.hrange);
            document.querySelectorAll('[data-hrange]').forEach(button => {button.classList.toggle('active', button === hrange); button.setAttribute('aria-pressed', String(button === hrange));});
            if (healthState.data) renderHealthTrend(healthState.data);
        }
        const peerAdd = e.target.closest('[data-health-peer-add]');
        if (peerAdd) { addHealthPeer(peerAdd.dataset.healthPeerAdd, peerAdd.dataset.name); return; }
        const peerRemove = e.target.closest('[data-health-peer-remove]');
        if (peerRemove) { removeHealthPeer(peerRemove.dataset.healthPeerRemove); return; }
        const pageBtn = e.target.closest('[data-list-page]');
        if (pageBtn && !pageBtn.disabled) {
            const kind = pageBtn.dataset.listPage;
            const target = Number(pageBtn.dataset.page);
            const list = kind === 'news' ? pulseNewsRecords : pulseResearchRecords;
            const pages = Math.max(1, Math.ceil(list.length / PULSE_PAGE_SIZE));
            if (Number.isFinite(target) && target >= 0 && target < pages) {
                pulsePage[kind] = target;
                if (kind === 'news') renderNews(pulseNewsRecords);
                else renderResearch(pulseResearchRecords, {}, pulseResearchTotal);
                e.preventDefault();
                return;
            }
        }
        const scoreCard = e.target.closest('[data-score-dimension]');
        if (scoreCard) {
            const dimension = scoreCard.dataset.scoreDimension;
            const alreadyOpen = scoreCard.classList.contains('open');
            renderScoreDetail(alreadyOpen ? null : dimension);
            return;
        }
        const healthPick = e.target.closest('[data-health-pick]');
        if (healthPick) {
            selectStock({code: healthPick.dataset.healthPick, name: healthPick.dataset.name}, false);
            loadHealth(state.stock);
            return;
        }
        const pulsePick = e.target.closest('[data-pulse-pick]');
        if (pulsePick) {
            selectStock({code: pulsePick.dataset.pulsePick, name: pulsePick.dataset.name}, false);
            loadPulse(state.stock);
            return;
        }
    });

})();
