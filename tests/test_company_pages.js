const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {registerTestUser} = require('./register_test_user');

(async () => {
    const browser = await chromium.launch({headless:true, channel:'chrome'});
    const root = process.env.FIN_REPORT_TEST_URL || 'http://127.0.0.1:5230';
    try {
        const context = await browser.newContext({viewport:{width:1440,height:1000}});
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));

        const periods = ['202403','202406','202409','202412','202503','202506','202509','202512','202603','202606','202609','202612'];
        const timeline = {
            stock_code: '300750.SZ',
            latest_period: '202612',
            periods: periods.map((period, index) => ({
                period,
                label: `${period.slice(0,4)}-${period.slice(4,6)}`,
                metrics: {
                    '营业总收入': 3.5e10 + index * 2e9,
                    '归母净利润': 4.5e9 + index * 3e8,
                    '营业总收入增长率': 10 + index,
                    '归属母公司净利润增长率': 12 + index,
                    '毛利率': 22 + index * 0.3,
                    '销售净利率': 12 + index * 0.2,
                    '净资产收益率(ROE)': 15 + index * 0.4,
                    '总资产报酬率(ROA)': 8 + index * 0.2,
                    '应收账款周转率': 3 + index * 0.1,
                    '存货周转率': 2 + index * 0.05,
                    '总资产周转率': 0.6 + index * 0.02,
                    '资产负债率': 60 - index * 0.3,
                    '流动比率': 1.2 + index * 0.02,
                    '速动比率': 1.0 + index * 0.02,
                    '经营现金流量净额': 2e10 + index * 1e9,
                    '经营性现金净流量/营业总收入': 18 + index * 0.2,
                    '经营活动净现金/归属母公司的净利润': 1.2 + index * 0.02,
                },
            })),
            metric_meta: {
                '营业总收入': {group:'成长', percent:false, higher_better:true},
                '归母净利润': {group:'成长', percent:false, higher_better:true},
                '营业总收入增长率': {group:'成长', percent:true, higher_better:true},
                '归属母公司净利润增长率': {group:'成长', percent:true, higher_better:true},
                '毛利率': {group:'盈利', percent:true, higher_better:true},
                '销售净利率': {group:'盈利', percent:true, higher_better:true},
                '净资产收益率(ROE)': {group:'盈利', percent:true, higher_better:true},
                '总资产报酬率(ROA)': {group:'盈利', percent:true, higher_better:true},
                '应收账款周转率': {group:'运营', percent:false, higher_better:true},
                '存货周转率': {group:'运营', percent:false, higher_better:true},
                '总资产周转率': {group:'运营', percent:false, higher_better:true},
                '资产负债率': {group:'偿债', percent:true, higher_better:false},
                '流动比率': {group:'偿债', percent:false, higher_better:true},
                '速动比率': {group:'偿债', percent:false, higher_better:true},
                '经营现金流量净额': {group:'现金流', percent:false, higher_better:true},
                '经营性现金净流量/营业总收入': {group:'现金流', percent:true, higher_better:true},
                '经营活动净现金/归属母公司的净利润': {group:'现金流', percent:false, higher_better:true},
            },
            generated_at: '2026-10-23 20:00:00',
            source: 'akshare.stock_financial_abstract',
        };

        const notices = {records: [
            {code:'300750', name:'宁德时代', title:'关于2026年第三季度报告的公告', type:'三季度报告全文', date:'2026-10-20', url:'https://example.com/1'},
            {code:'300750', name:'宁德时代', title:'关于回购公司股份的进展公告', type:'回购进展情况', date:'2026-10-15', url:'https://example.com/2'},
            {code:'300750', name:'宁德时代', title:'关于董事会决议的公告', type:'董事会决议公告', date:'2026-10-10', url:'https://example.com/3'},
        ], generated_at:'2026-10-23 20:00:00'};
        const news = {records: [
            {title:'宁德时代三季度业绩超预期', summary:'公司发布三季报，营收同比增长。', time:'2026-10-21 09:30:00', source:'证券时报网', url:'https://example.com/n1'},
        ], generated_at:'2026-10-23 20:00:00'};
        const research = {records: [
            {date:'2026-09-20', title:'宁德时代三季报点评', institution:'中信证券', rating:'买入', url:'https://example.com/r1'},
            {date:'2026-08-15', title:'储能业务持续放量', institution:'国泰君安', rating:'增持', url:'https://example.com/r2'},
        ], rating_summary:{'买入':8,'增持':3,'持有':1}, total:24, generated_at:'2026-10-23 20:00:00'};

        await page.route('**/api/stock_notices?*', route => route.fulfill({json:notices}));
        await page.route('**/api/stock_news?*', route => route.fulfill({json:news}));
        await page.route('**/api/stock_research?*', route => route.fulfill({json:research}));
        await page.route('**/api/financial_timeline?*', route => route.fulfill({json:timeline}));
        await page.route('**/api/reports', route => route.fulfill({json:{reports:[]}}));
        await page.route('**/api/stock_snapshot?*', route => route.fulfill({json:{history:{records:[]},financial:{},spot:{}}}));
        await page.route('**/api/search_stocks?*', route => route.fulfill({json:{results:[
            {code:'300750.SZ', name:'宁德时代'},
        ]}}));

        const {username, password} = await registerTestUser(page, root);
        await page.goto(root + '/login');
        await page.fill('#username',username); await page.fill('#password',password);
        await page.click('button[type=submit]'); await page.waitForURL('**/chat');

        // 选择股票
        await page.fill('#stockSearch','300750');
        await page.waitForSelector('.search-result');
        await page.locator('.search-result').first().click();
        assert.equal(await page.locator('#selectedStockName').textContent(),'宁德时代');

        // 公司动态
        await page.click('.nav-item[data-view="pulse"]');
        await page.waitForFunction(() => document.querySelectorAll('#noticeList .notice-item').length > 0);
        assert.equal(await page.locator('#noticeList .notice-item').count(),3);
        assert.equal(await page.locator('#newsList .news-item').count(),1);
        assert.equal(await page.locator('#researchList .research-item').count(),2);
        assert.ok((await page.locator('#ratingPanel').textContent()).includes('买入'));
        assert.equal(await page.locator('#pulseStats .pulse-stat').count(),4);
        assert.ok((await page.locator('#pulseTitle').textContent()).includes('宁德时代'));

        // 公告类型筛选
        await page.click('#noticeFilter .notice-filter-btn:has-text("回购进展情况")');
        await page.waitForFunction(() => document.querySelectorAll('#noticeList .notice-item').length === 1);
        await page.click('#noticeFilter .notice-filter-btn:has-text("全部")');
        await page.waitForFunction(() => document.querySelectorAll('#noticeList .notice-item').length === 3);

        // 公司体检
        await page.click('.nav-item[data-view="health"]');
        await page.waitForFunction(() => document.querySelectorAll('#healthScores .health-score-card').length === 6);
        assert.equal(await page.locator('#healthTrend .health-mini-chart').count(),4);
        assert.ok((await page.locator('#healthPeriod').textContent()).includes('2026'));
        const rows = await page.locator('#healthTableBody tr').count();
        assert.ok(rows >= 10, '指标明细应有足够行数，实际 ' + rows);
        assert.equal(await page.locator('#healthTableHead th').count(),7);

        // 切换区间
        await page.click('[data-hrange="8"]');
        await page.waitForTimeout(150);
        assert.equal(await page.locator('#healthTableHead th').count(),7);

        // 布局无横向溢出
        for (const width of [1280,1440,1920]) {
            await page.setViewportSize({width,height:900});
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false,`horizontal overflow at ${width}px`);
        }
        assert.deepEqual(errors,[]);
        console.log('Company pages QA passed: pulse view (notices filter, news, ratings, stats) and health view (five-dimension scores, trend charts, metric table, range switch) at 1280–1920px.');
    } finally {await browser.close();}
})().catch(error => {console.error(error);process.exitCode = 1;});
