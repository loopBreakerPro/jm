'use strict';
document.getElementById('login').addEventListener('submit', async function(event) {
  event.preventDefault();
  const button = document.getElementById('submit');
  const error = document.getElementById('error');
  button.disabled = true;
  error.textContent = '';
  try {
    const response = await fetch('/auth/login', {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: document.getElementById('username').value,
                            password: document.getElementById('password').value})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || '登录失败');
    location.replace('/');
  } catch (err) {
    error.textContent = err.message || '连接失败，请稍后再试';
  } finally { button.disabled = false; }
});
