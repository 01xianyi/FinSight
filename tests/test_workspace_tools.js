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
        const companies = [{code:'600519',name:'贵州茅台'},{code:'000001',name:'平安银行'}];
        const dates = Array.from({length:10},(_,index) => `2026-09-${String(index+1).padStart(2,'0')}`);
        const closes = [[100,110,120,96,102,108,113,111,115,110],[50,60,52,58,55,61,54,59,60,65]];
        const report = {filename:'600519.SH_贵州茅台_stock_analysis.md',stock_code:'600519.SH',stock_name:'贵州茅台',report_type:'股票分析报告',created_at:'2026-10-23 10:00',report_mode:'full_report'};
        let reportDeleted = false;
        let deleteRequests = 0;
        await page.route('**/api/reports', route => route.fulfill({json:{reports:reportDeleted ? [] : [report]}}));
        await page.route('**/api/reports/**', route => {
            if (route.request().method() !== 'DELETE') return route.continue();
            reportDeleted = true;
            deleteRequests++;
            return route.fulfill({json:{deleted:[report.filename]}});
        });
        await page.route('**/api/stock_snapshot?*', route => {
            const code = new URL(route.request().url()).searchParams.get('code').split('.')[0];
            const index = companies.findIndex(stock => stock.code === code);
            const records = (closes[index] || closes[0]).map((price,day) => ({'日期':dates[day],'收盘':price}));
            return route.fulfill({json:{history:{records},price_date:records.at(-1)['日期'],financial:{},spot:{}}});
        });
        await page.route('**/api/search_stocks?*', route => {
            const query = new URL(route.request().url()).searchParams.get('q');
            return route.fulfill({json:{results:companies.filter(stock => stock.code.includes(query) || stock.name.includes(query)).map(stock => ({...stock,code:stock.code+(stock.code.startsWith('6') ? '.SH' : '.SZ')}))}});
        });

        const {username, password} = await registerTestUser(page, root);
        await page.goto(root + '/login');
        await page.fill('#username',username); await page.fill('#password',password);
        await page.click('button[type=submit]'); await page.waitForURL('**/chat');
        await page.waitForSelector('#recentReports [data-open-report]');
        assert.equal(await page.locator('.tool-launchers button').count(),1);
        assert.equal(await page.locator('.nav-item[data-view="valuation"], .nav-item[data-view="planner"]').count(),0);
        assert.equal(await page.locator('#valuationView, #plannerView').count(),0);
        assert.equal(await page.locator('.report-section-card').count(),4);
        assert.equal(await page.locator('[data-type]').count(),0);

        await page.click('#startResearch');
        assert.equal(await page.locator('#stockSearch').evaluate(element => element === document.activeElement),true);
        await page.fill('#stockSearch','600519');
        await page.waitForSelector('.search-result');
        await page.locator('.search-result').first().click();
        assert.equal(await page.locator('#selectedStockName').textContent(),'贵州茅台');
        assert.equal(await page.locator('#generateButton').isEnabled(),true);
        await page.click('#startResearch');
        assert.equal(await page.locator('#generateButton').evaluate(element => element === document.activeElement),true);

        await page.click('.tool-launchers button');
        await page.waitForFunction(() => !document.getElementById('peersView').classList.contains('hidden'));
        async function addPeer(code) {
            await page.fill('#peerSearch',code);
            await page.waitForSelector(`#peerResults [data-peer-add^="${code}"]`);
            await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter');
        }
        await addPeer('600519'); await addPeer('000001');
        await page.waitForFunction(() => document.querySelectorAll('.peer-line').length === 2);
        assert.ok((await page.locator('.peer-card').first().textContent()).includes('+10.00%'));
        assert.ok((await page.locator('.peer-card').nth(1).textContent()).includes('+30.00%'));
        assert.ok((await page.locator('#peerInterval').textContent()).includes('10 个共同交易日'));

        await page.click('.nav-item[data-view="library"]');
        await page.waitForSelector(`#reportTable [data-delete-report="${report.filename}"]`);
        page.once('dialog', dialog => dialog.accept());
        await page.click(`#reportTable [data-delete-report="${report.filename}"]`);
        await page.waitForFunction(() => document.querySelectorAll('#reportTable [data-open-report]').length === 0);
        assert.equal(deleteRequests,1);
        assert.ok((await page.locator('#reportTable').textContent()).includes('没有符合条件的报告'));

        for (const width of [1280,1440,1920]) {
            await page.setViewportSize({width,height:900});
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),false,`horizontal overflow at ${width}px`);
        }
        assert.deepEqual(errors,[]);
        console.log('Workspace QA passed: removed tools, four-section report outline, working research entry, company comparison, report deletion UI and desktop layouts.');
    } finally {await browser.close();}
})().catch(error => {console.error(error);process.exitCode = 1;});
