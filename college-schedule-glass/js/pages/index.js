// Каталог групп: поиск и фильтр по курсу. Только показ строк.
(function () {
  var list = document.getElementById('group-list');
  if (!list) return;

  var rows = Array.prototype.slice.call(list.querySelectorAll('.group-row'));
  var input = document.getElementById('group-search');
  var chips = Array.prototype.slice.call(document.querySelectorAll('[data-course]'));
  var empty = document.getElementById('group-empty');
  var reset = document.getElementById('reset-filters');
  var course = 'all';

  function normalize(value) {
    return (value || '').toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim();
  }

  function apply() {
    var query = normalize(input ? input.value : '');
    var visible = 0;

    rows.forEach(function (row) {
      var byCourse = course === 'all' || row.getAttribute('data-course') === course;
      var byText = !query || normalize(row.getAttribute('data-search')).indexOf(query) !== -1;
      var show = byCourse && byText;
      row.hidden = !show;
      if (show) visible += 1;
    });

    if (empty) empty.hidden = visible !== 0;
  }

  chips.forEach(function (chip) {
    chip.addEventListener('click', function () {
      course = chip.getAttribute('data-course');
      chips.forEach(function (item) {
        item.setAttribute('aria-pressed', String(item === chip));
      });
      apply();
    });
  });

  if (input) input.addEventListener('input', apply);

  if (reset) {
    reset.addEventListener('click', function () {
      course = 'all';
      if (input) input.value = '';
      chips.forEach(function (item) {
        item.setAttribute('aria-pressed', String(item.getAttribute('data-course') === 'all'));
      });
      apply();
      if (input) input.focus();
    });
  }

  apply();
})();
