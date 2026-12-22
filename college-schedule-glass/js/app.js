// Показ-слой: копирование ссылок, тост, демо-сообщения. Без запросов и хранения данных.
(function () {
  var toast = document.getElementById('toast');
  var toastTimer = null;
  var CHECK_ICON = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m3.5 8.5 3 3 6-7" stroke-linecap="square"></path></svg>';

  function showToast(message) {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add('is-visible');
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () {
      toast.classList.remove('is-visible');
    }, 2400);
  }

  function legacyCopy(text) {
    var area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.top = '-1000px';
    document.body.appendChild(area);
    area.select();
    var copied = false;
    try { copied = document.execCommand('copy'); } catch (error) { copied = false; }
    document.body.removeChild(area);
    return copied;
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      if (legacyCopy(text)) resolve();
      else reject(new Error('copy failed'));
    });
  }

  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-copy]');
    if (!button) return;
    event.preventDefault();

    var path = button.getAttribute('data-copy');
    var url = 'https://para.college' + path;
    var iconOnly = button.hasAttribute('data-copy-icon');
    var original = button.innerHTML;

    copyText(url).then(function () {
      if (iconOnly) {
        button.innerHTML = CHECK_ICON;
      } else {
        button.textContent = 'скопировано';
      }
      button.classList.add('is-copied');
      showToast('ссылка скопирована · ' + path);
      window.setTimeout(function () {
        button.innerHTML = original;
        button.classList.remove('is-copied');
      }, 2400);
    }).catch(function () {
      showToast('не удалось скопировать — выделите ссылку вручную');
    });
  });

  document.addEventListener('click', function (event) {
    var demo = event.target.closest('[data-demo-message]');
    if (!demo) return;
    showToast(demo.getAttribute('data-demo-message'));
  });

  document.addEventListener('submit', function (event) {
    var form = event.target.closest('form.search');
    if (!form) return;
    event.preventDefault();
  });

  var themeToggle = document.getElementById('theme-toggle');
  if (themeToggle) {
    var themeLabel = themeToggle.querySelector('[data-theme-label]');
    var root = document.documentElement;

    var setTheme = function (dark) {
      if (dark) root.setAttribute('data-theme', 'dark');
      else root.setAttribute('data-theme', 'light');
      themeToggle.setAttribute('aria-pressed', String(dark));
      themeToggle.setAttribute('aria-label', dark ? 'Включить светлую тему' : 'Включить тёмную тему');
      if (themeLabel) themeLabel.textContent = dark ? 'светлая' : 'тёмная';
    };

    themeToggle.addEventListener('click', function () {
      setTheme(root.getAttribute('data-theme') !== 'dark');
    });
  }
})();

