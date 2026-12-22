// Фильтр аудиторий: поиск и корпус. Только показ карточек.
(function () {
  var grid = document.getElementById('room-grid');
  if (!grid) return;

  var tiles = Array.prototype.slice.call(grid.querySelectorAll('.room-tile'));
  var input = document.getElementById('room-search');
  var chips = Array.prototype.slice.call(document.querySelectorAll('[data-building]'));
  var empty = document.getElementById('rooms-empty');
  var count = document.getElementById('rooms-count');
  var reset = document.getElementById('rooms-reset');
  var total = tiles.length;
  var building = 'all';

  function normalize(value) {
    return (value || '').toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim();
  }

  function plural(number, one, few, many) {
    var mod10 = number % 10;
    var mod100 = number % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }

  function apply() {
    var query = normalize(input ? input.value : '');
    var visible = 0;

    tiles.forEach(function (tile) {
      var byBuilding = building === 'all' || tile.getAttribute('data-building') === building;
      var byText = !query || normalize(tile.getAttribute('data-search')).indexOf(query) !== -1;
      var show = byBuilding && byText;
      tile.hidden = !show;
      if (show) visible += 1;
    });

    if (empty) empty.hidden = visible !== 0;
    if (count) {
      count.textContent = visible === total
        ? total + ' ' + plural(total, 'помещение', 'помещения', 'помещений')
        : visible + ' из ' + total;
    }
  }

  chips.forEach(function (chip) {
    chip.addEventListener('click', function () {
      building = chip.getAttribute('data-building');
      chips.forEach(function (item) {
        item.setAttribute('aria-pressed', String(item === chip));
      });
      apply();
    });
  });

  if (input) input.addEventListener('input', apply);

  if (reset) {
    reset.addEventListener('click', function () {
      building = 'all';
      if (input) input.value = '';
      chips.forEach(function (item) {
        item.setAttribute('aria-pressed', String(item.getAttribute('data-building') === 'all'));
      });
      apply();
      if (input) input.focus();
    });
  }

  apply();
})();
