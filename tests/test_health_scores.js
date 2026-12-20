// 验证公司体检的新交互：评分卡解释、展开依据、趋势叠加同业
const {chromium} = require('playwright');
const {registerTestUser} = require('./register_test_user');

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

        await page.locator('.nav-item[data-view="health"]').first().click();
        await page.waitForTimeout(800);
        await page.locator('button[data-health-pick]:visible').first().click();
        await page.waitForTimeout(9000);

        const cards = await page.locator('.health-score-card').count();
        console.log('评分卡数量:', cards);
        const asks = await page.locator('.health-score-ask').allTextContents();
        console.log('简要解释:', JSON.stringify(asks));

        // 展开第一个维度
        await page.locator('.health-score-card').first().click();
        await page.waitForTimeout(400);
        const detailVisible = await page.locator('#healthScoreDetail').isVisible();
        const detailTitle = await page.locator('#healthScoreDetail h3').textContent();
        const rowCount = await page.locator('.score-detail-row').count();
        const rowTexts = await page.locator('.score-detail-text').allTextContents();
        console.log('依据面板可见:', detailVisible, '| 标题:', detailTitle, '| 指标行:', rowCount);
        console.log('首行解释:', rowTexts[0]);
        await page.screenshot({path: 'artifacts/best-practice/health-detail-1440.png', animations: 'disabled'});

        // 再点一次收起
        await page.locator('.health-score-card').first().click();
        await page.waitForTimeout(300);
        console.log('再次点击后收起:', !(await page.locator('#healthScoreDetail').isVisible()));

        // 加一个同业对比标的
        const input = page.locator('#healthPeerInput');
        if (await input.count()) {
            await input.click();
            await page.waitForTimeout(300);
            const option = page.locator('[data-health-peer-add]').first();
            if (await option.count()) {
                const name = await option.textContent();
                await option.click();
                await page.waitForTimeout(7000);
                const legend = await page.locator('.trend-legend-item').count();
                const hasPeers = await page.locator('.health-mini-chart.has-peers').count();
                console.log('已加入对比:', name.trim(), '| 趋势图叠加:', hasPeers, '| 图例项:', legend);
                await page.screenshot({path: 'artifacts/best-practice/health-peers-1440.png', animations: 'disabled'});
            }
        }

        console.log('页面错误:', errors.length ? errors : '无');
    } finally {
        await browser.close();
    }
})();
