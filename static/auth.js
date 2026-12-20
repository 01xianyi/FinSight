document.querySelectorAll('[data-toggle-password]').forEach(button => {
    button.addEventListener('click', () => {
        const input = document.getElementById(button.dataset.togglePassword);
        const shown = input.type === 'password';
        input.type = shown ? 'text' : 'password';
        button.setAttribute('aria-label', shown ? '隐藏密码' : '显示密码');
        button.setAttribute('aria-pressed', String(shown));
    });
});
const confirmation = document.getElementById('confirmPassword');
if (confirmation) {
    const password = document.getElementById('password');
    const validate = () => confirmation.setCustomValidity(confirmation.value !== password.value ? '两次输入的密码不一致' : '');
    confirmation.addEventListener('input', validate);
    password.addEventListener('input', validate);
}
document.querySelector('form')?.addEventListener('submit', event => {
    if (event.target.checkValidity()) {
        const button = event.target.querySelector('[type="submit"]');
        button.disabled = true;
        button.textContent = '请稍候...';
    }
});
