const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');
const {registerTestUser} = require('./register_test_user');

(async () => {
    const browser = await chromium.launch({headless:true, channel:'chrome'});
    const root = process.env.FIN_REPORT_TEST_URL || 'http://127.0.0.1:5230';
    fs.mkdirSync('artifacts', {recursive:true});
    try {
        const context = await browser.newContext({viewport:{width:1366,height:768}, permissions:['clipboard-read','clipboard-write']});
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        const {username, password} = await registerTestUser(page, root);
        await page.goto(root + '/login');
        await page.fill('#username',username); await page.fill('#password',password);
        await page.click('button[type=submit]'); await page.waitForURL('**/chat');
        await page.waitForSelector('#recentReports [data-open-report]');
        await page.locator('#recentReports [data-open-report]').first().click();
        await page.waitForSelector('#reportContent h1');

        const answer = '## 核心观点\n\n' + Array.from({length:18}, (_, index) =>
            `**${index+1}. 财务与经营质量**\n\n营业收入增长需要结合现金流与库存变化判断；报告中的假设应当与最新财务数据交叉核实。\n\n`
        ).join('') + '| 跟踪维度 | 需要核实的事实 |\n| --- | --- |\n| 现金流 | 利润与现金流的一致性 |\n| 库存 | 渠道库存与销售进度 |\n\n最后一条结论：持续跟踪风险变化。';
        let submitted;
        await page.route('**/ask_question_stream', route => {
            submitted = route.request().postDataJSON();
            return route.fulfill({contentType:'text/event-stream',body:
                'data: ' + JSON.stringify({event:'answer_chunk',details:{chunk:answer}}) + '\n\n' +
                'data: ' + JSON.stringify({status:'completed',answer}) + '\n\n'
            });
        });
        await page.fill('#questionInput','请帮我完整解释报告中的核心观点。');
        await page.click('#sendQuestion'); await page.waitForSelector('.message-copy');
        assert.ok((await page.locator('.message.assistant').textContent()).includes('最后一条结论'));
        assert.equal(await page.locator('#questionSuggestions').isVisible(),false);
        await page.locator('.message-copy').click();
        assert.equal((await page.evaluate(() => navigator.clipboard.readText())).replace(/\r\n/g,'\n'),answer);

        async function checkLayout() {
            const layout = await page.evaluate(() => {
                const messages = document.getElementById('chatMessages'), mr = messages.getBoundingClientRect();
                const composer = document.getElementById('questionForm').getBoundingClientRect();
                const heading = document.getElementById('assistantHeading').getBoundingClientRect();
                const last = messages.lastElementChild.getBoundingClientRect();
                const toast = document.querySelector('.toast')?.getBoundingClientRect();
                const intersects = (a,b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
                return {
                    height:mr.height, messageBottom:mr.bottom, composerTop:composer.top, composerBottom:composer.bottom,
                    headingBottom:heading.bottom, messageTop:mr.top, lastBottom:last.bottom, viewport:innerHeight,
                    bottomGap:messages.scrollHeight - messages.clientHeight - messages.scrollTop,
                    toastOverlaps:toast ? intersects(toast,mr) || intersects(toast,composer) : false,
                    horizontalOverflow:messages.scrollWidth > messages.clientWidth,
                    pageOverflow:document.documentElement.scrollWidth > innerWidth,
                    conversationFont:getComputedStyle(messages.querySelector('.message-body')).fontSize
                };
            });
            assert.ok(layout.height >= 220, JSON.stringify(layout));
            assert.ok(layout.messageBottom <= layout.composerTop, JSON.stringify(layout));
            assert.ok(layout.headingBottom <= layout.messageTop, JSON.stringify(layout));
            assert.ok(layout.composerBottom <= layout.viewport - 8, JSON.stringify(layout));
            assert.ok(layout.lastBottom <= layout.messageBottom + 1, JSON.stringify(layout));
            assert.ok(layout.bottomGap <= 1, JSON.stringify(layout));
            assert.equal(layout.toastOverlaps,false);
            assert.equal(layout.horizontalOverflow,false);
            assert.equal(layout.pageOverflow,false);
            assert.equal(layout.conversationFont,'14px');
        }
        for (const viewport of [{width:1280,height:720},{width:1366,height:768},{width:1440,height:900},{width:1920,height:1080}]) {
            await page.setViewportSize(viewport);
            await page.evaluate(() => window.dispatchEvent(new Event('resize')));
            await checkLayout();
        }
        await page.setViewportSize({width:1366,height:768});
        await page.evaluate(() => window.dispatchEvent(new Event('resize')));
        await page.screenshot({path:'artifacts/finsight-chat-refined.png',animations:'disabled'});
        await page.locator('#chatMessages').evaluate(element => {element.scrollTop = 0;});
        await page.waitForSelector('#chatPosition:not(.hidden)');
        assert.ok((await page.locator('#chatMessages').textContent()).includes('1. 财务与经营质量'));
        await page.click('#jumpToLatest');
        await page.waitForSelector('#chatPosition',{state:'hidden'});
        await checkLayout();

        await page.click('#expandChat');
        await page.waitForFunction(() => document.getElementById('chatDialog').open);
        assert.equal(await page.locator('.chat-dialog .message.assistant').count(),1);
        assert.equal(await page.locator('.chat-dialog .message-body').first().evaluate(element => getComputedStyle(element).fontSize),'16px');
        await page.screenshot({path:'artifacts/finsight-chat-expanded.png',animations:'disabled'});
        await page.keyboard.press('Escape');
        await page.waitForFunction(() => !document.getElementById('chatDialog').open);
        assert.equal(await page.locator('#researchAssistant .message.assistant').count(),1);
        await checkLayout();

        await page.click('#expandChat');
        await page.keyboard.press('Control+k');
        await page.waitForFunction(() => !document.getElementById('chatDialog').open && document.activeElement.id === 'stockSearch');
        assert.equal(await page.locator('#researchAssistant .message.assistant').count(),1);
        await page.keyboard.press('Escape');

        await page.fill('#questionInput','再说明现金流与利润的关系。'); await page.click('#sendQuestion');
        await page.waitForFunction(() => document.querySelectorAll('.message-copy').length === 2);
        assert.equal(submitted.conversation_history.length,2);
        await checkLayout();

        // Feed separate SSE fragments while the reader looks back through earlier messages.
        await page.unroute('**/ask_question_stream');
        await page.evaluate(() => {
            const originalFetch = window.fetch;
            window.fetch = (url, options) => {
                if (url !== '/ask_question_stream') return originalFetch(url,options);
                const stream = new ReadableStream({start(controller) {
                    window.pushTestAnswer = data => controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(data) + '\n\n'));
                    window.endTestAnswer = () => controller.close();
                }});
                return Promise.resolve(new Response(stream,{headers:{'Content-Type':'text/event-stream'}}));
            };
        });
        await page.fill('#questionInput','生成过程中，我需要回看之前的分析。');
        await page.click('#sendQuestion');
        await page.evaluate(answer => window.pushTestAnswer({event:'answer_chunk',details:{chunk:answer}}),answer);
        await page.waitForFunction(() => document.querySelector('.message.assistant:last-child').textContent.includes('最后一条结论'));
        await page.locator('#chatMessages').evaluate(element => {element.scrollTop = 0;});
        await page.waitForSelector('#chatPosition:not(.hidden)');
        const position = await page.locator('#chatMessages').evaluate(element => element.scrollTop);
        const extra = '\n\n追加内容：持续生成时，应保持你正在阅读的位置。';
        await page.evaluate(extra => window.pushTestAnswer({event:'answer_chunk',details:{chunk:extra}}),extra);
        await page.waitForFunction(() => document.querySelector('.message.assistant:last-child').textContent.includes('追加内容'));
        assert.ok(Math.abs((await page.locator('#chatMessages').evaluate(element => element.scrollTop))-position) <= 1);
        assert.equal(await page.locator('#chatPosition').isVisible(),true);
        await page.click('#jumpToLatest');
        const tail = '\n\n最终补充：回到底部后继续跟随最新回答。';
        await page.evaluate(tail => window.pushTestAnswer({event:'answer_chunk',details:{chunk:tail}}),tail);
        await page.waitForFunction(() => document.querySelector('.message.assistant:last-child').textContent.includes('最终补充'));
        await page.evaluate(answer => {window.pushTestAnswer({status:'completed',answer}); window.endTestAnswer();},answer + extra + tail);
        await page.waitForFunction(() => document.querySelectorAll('.message-copy').length === 3);
        await checkLayout();

        await page.fill('#questionInput','中断时也需要保留已经收到的分析。'); await page.click('#sendQuestion');
        await page.evaluate(() => {
            window.pushTestAnswer({event:'answer_chunk',details:{chunk:'已经收到的分析内容，请继续核实关键事实。'}});
            window.pushTestAnswer({status:'error',error:'测试连接中断'});
            window.endTestAnswer();
        });
        await page.waitForSelector('.message-error');
        assert.ok((await page.locator('.message.assistant').last().textContent()).includes('已经收到的分析内容'));
        assert.equal(await page.locator('#sendQuestion').isVisible(),true);
        assert.equal(await page.locator('#stopAnswer').isVisible(),false);
        await page.click('#clearChat');
        assert.equal(await page.locator('#questionSuggestions').isVisible(),true);
        assert.equal(await page.locator('.message').count(),0);
        assert.deepEqual(errors,[]);
        console.log('Chat layout QA passed: complete long answers, readable typography, 1280–1920px desktops, fixed composer, no toast overlap, wide dialog, multi-turn history, streaming scroll control and retained partial answers.');
    } finally {await browser.close();}
})().catch(error => {console.error(error);process.exitCode = 1;});
