// 验证：数据采集阶段的逐项进度展示 + 研报/新闻翻页
const {chromium} = require('playwright');
const {registerTestUser} = require('./register_test_user');
const assert = require('node:assert/strict');

const ROOT = process.env.FIN_REPORT_TEST_URL || 'http://127.0.0.1:5230';

(async () => {
    const browser = await chromium.launch({headless: true, channel: 'chrome'});
    try {
        const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', e => errors.push(e.message));

        const {username, password} = await registerTestUser(page, ROOT);
        await page.goto(ROOT + '/login');
        await page.fill('input[name="username"]', username);
        await page.fill('input[name="password"]', password);
        await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
        await page.waitForTimeout(1200);

        // ── A. 采集进度 ────────────────────────────────────────────────
        await page.route('**/read_report/**', r => r.fulfill({status: 404, json: {error: 'not found'}}));
        await page.route('**/generate_report', r => r.fulfill({json: {task_id: 'collect-qa'}}));
        let poll = 0;
        await page.route('**/report_status/collect-qa', async r => {
            poll += 1;
            // 第一次返回部分完成，第二次返回全完成，模拟逐项推进
            const full = {
                spot: {component: 'spot', state: 'done'},
                history: {component: 'history', state: 'done'},
                financial: {component: 'financial', state: 'cached'},
                notices: {component: 'notices', state: 'done'},
                research: {component: 'research', state: 'failed', error: 'TimeoutError'},
            };
            const partial = {
                spot: {component: 'spot', state: 'done'},
                history: {component: 'history', state: 'running'},
            };
            r.fulfill({json: {status: '处理中', progress: {step: 'fetch_data', collect: poll <= 1 ? partial : full}}});
        });

        await page.keyboard.press('Control+k');
        await page.fill('#stockSearch', '600519');
        await page.waitForSelector('.search-result');
        await page.locator('.search-result').first().click();
        await page.click('#generateButton');
        await page.waitForSelector('#generationCollect:not(.hidden)');
        await page.waitForTimeout(300);
        const firstRows = await page.locator('.collect-row').count();
        const firstRunning = await page.locator('.collect-row.running').count();
        console.log('A1 首轮明细行:', firstRows, '| 进行中:', firstRunning);
        await page.waitForTimeout(2800);
        const rows = await page.locator('.collect-row').count();
        const done = await page.locator('.collect-row.done').count();
        const cached = await page.locator('.collect-row.cached').count();
        const failed = await page.locator('.collect-row.failed').count();
        const progressText = await page.locator('.collect-progress > span').first().textContent();
        console.log('A2 明细行:', rows, '| 完成:', done, '| 缓存:', cached, '| 失败:', failed, '| 进度:', progressText.trim());
        console.log('A3 标签:', (await page.locator('.collect-name').allTextContents()).join(' / '));
        await page.screenshot({path: 'artifacts/best-practice/collect-progress.png', animations: 'disabled'});
        assert.ok(rows >= 5, '采集明细应逐项展示');
        assert.ok(failed >= 1, '失败项应标出');
        await page.click('#cancelGeneration');
        await page.unroute('**/read_report/**');
        await page.unroute('**/generate_report');
        await page.unroute('**/report_status/collect-qa');

        // ── B. 翻页 ────────────────────────────────────────────────────
        const fakeNews = Array.from({length: 23}, (_, i) => ({
            title: `测试新闻 ${i + 1}`, summary: `摘要 ${i + 1}`, time: `2026-10-${String(20 - (i % 15)).padStart(2, '0')} 10:00:00`,
            source: '测试来源', url: 'https://example.com/n' + i,
        }));
        const fakeResearch = Array.from({length: 47}, (_, i) => ({
            date: `2026-0${(i % 9) + 1}-15`, title: `研报标题 ${i + 1}`, institution: `机构 ${i + 1}`,
            rating: ['买入', '增持', '持有'][i % 3], url: 'https://example.com/r' + i,
        }));
        await page.route('**/api/stock_news**', r => r.fulfill({json: {records: fakeNews, generated_at: '2026-10-24 12:00:00'}}));
        await page.route('**/api/stock_research**', r => r.fulfill({json: {records: fakeResearch, rating_summary: {买入: 20, 增持: 15, 持有: 12}, total: 47, generated_at: '2026-10-24 12:00:00'}}));
        await page.route('**/api/stock_notices**', r => r.fulfill({json: {records: [], generated_at: '2026-10-24 12:00:00'}}));
        await page.route('**/api/news_analysis**', r => r.fulfill({json: {analysis: '测试分析', generated_at: '2026-10-24 12:00:00'}}));

        await page.locator('.nav-item[data-view="pulse"]').first().click();
        await page.waitForTimeout(600);
        const pick = page.locator('button[data-pulse-pick]:visible').first();
        if (await pick.count()) await pick.click();
        await page.waitForTimeout(2500);

        const newsPerPage = await page.locator('#newsList .news-item').count();
        const newsPager = await page.locator('#newsList .list-pager').count();
        const newsInfo = newsPager ? (await page.locator('#newsList .list-pager-info').textContent()) : '无翻页条';
        console.log('B1 新闻每页:', newsPerPage, '| 翻页条:', newsPager, '|', newsInfo.trim());
        assert.equal(newsPerPage, 10, '新闻每页应为 10 条');
        assert.equal(newsPager, 1);

        await page.locator('#newsList [data-list-page="news"][data-page="1"]').first().click();
        await page.waitForTimeout(300);
        const newsSecond = await page.locator('#newsList .news-item').count();
        const newsInfo2 = (await page.locator('#newsList .list-pager-info').textContent()).trim();
        console.log('B2 翻到第 2 页:', newsSecond, '条 |', newsInfo2);
        assert.ok(newsSecond > 0 && newsInfo2.includes('11–'));

        const researchPerPage = await page.locator('#researchList .research-item').count();
        const researchPager = await page.locator('#researchList .list-pager').count();
        const researchInfo = researchPager ? (await page.locator('#researchList .list-pager-info').textContent()) : '无翻页条';
        console.log('B3 研报每页:', researchPerPage, '| 翻页条:', researchPager, '|', researchInfo.trim());
        assert.equal(researchPerPage, 10);
        assert.equal(researchPager, 1);

        await page.locator('#researchList [data-list-page="research"][data-page="4"]').first().click();
        await page.waitForTimeout(300);
        const researchLast = await page.locator('#researchList .research-item').count();
        const researchInfo2 = (await page.locator('#researchList .list-pager-info').textContent()).trim();
        console.log('B4 翻到第 5 页（末页）:', researchLast, '条 |', researchInfo2);
        assert.ok(researchInfo2.includes('47'), '末页应显示总数 47');
        await page.screenshot({path: 'artifacts/best-practice/list-pager.png', animations: 'disabled'});

        console.log('页面错误:', errors.length ? errors : '无');
    } finally {
        await browser.close();
    }
})();
