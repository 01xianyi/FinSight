const {randomUUID} = require('node:crypto');
const assert = require('node:assert/strict');

async function registerTestUser(page, root) {
    const username = `test-${randomUUID()}`;
    const password = randomUUID();
    const response = await page.request.post(`${root}/register`, {
        form: {username, password, confirmPassword: password}, maxRedirects: 0,
    });
    assert.equal(response.status(), 302, 'Could not register an isolated test user');
    return {username, password};
}

module.exports = {registerTestUser};
