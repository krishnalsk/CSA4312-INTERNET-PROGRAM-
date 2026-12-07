// Compare checkboxes: at most 3 products, button needs at least 2
(function () {
  var boxes = document.querySelectorAll('.compare-check');
  var bar = document.getElementById('compareBar');
  if (boxes.length && bar) {
    var count = document.getElementById('compareCount');
    var button = document.getElementById('compareButton');
    function refresh() {
      var checked = document.querySelectorAll('.compare-check:checked').length;
      count.textContent = checked;
      button.disabled = checked < 2;
      boxes.forEach(function (b) { if (!b.checked) b.disabled = checked >= 3; });
    }
    boxes.forEach(function (b) { b.addEventListener('change', refresh); });
    refresh();
  }
  // Show the number next to each importance slider
  document.querySelectorAll('input[type=range]').forEach(function (r) {
    var out = document.getElementById(r.id + '_out');
    if (out) { r.addEventListener('input', function () { out.textContent = r.value; }); }
  });
  // Confirm before deleting
  document.querySelectorAll('form[data-confirm]').forEach(function (f) {
    f.addEventListener('submit', function (e) { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
  });
})();
