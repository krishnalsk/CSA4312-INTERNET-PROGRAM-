(function () {
  // Compare checkboxes: max 3 products, button requires >= 2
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

  // Range slider live readout on consultation page
  document.querySelectorAll('input[type=range]').forEach(function (r) {
    var out = document.getElementById(r.id + '_out');
    if (out) {
      r.addEventListener('input', function () { out.textContent = r.value; });
    }
  });

  // Delete / destructive action confirmation
  document.querySelectorAll('form[data-confirm]').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      if (!confirm(f.dataset.confirm)) e.preventDefault();
    });
  });

  // Product detail image gallery thumbnail switcher
  var mainImg = document.getElementById('detailMainImg');
  if (mainImg) {
    document.querySelectorAll('.gallery-thumb').forEach(function (btn) {
      btn.addEventListener('click', function () {
        mainImg.src = btn.dataset.src;
        document.querySelectorAll('.gallery-thumb').forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
      });
    });
  }

  // AJAX Wishlist toggle
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute('content') : '';
  document.querySelectorAll('.wish-toggle-form').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      fetch(form.action, {
        method: 'POST',
        headers: {
          'X-Requested-With': 'XMLHttpRequest',
          'X-CSRFToken': csrfToken
        }
      })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (!data.ok) return;
          var btn = form.querySelector('.wish-btn');
          var icon = btn.querySelector('i');
          if (data.added) {
            btn.classList.add('active');
            icon.className = 'bi bi-heart-fill';
          } else {
            btn.classList.remove('active');
            icon.className = 'bi bi-heart';
          }
          var badge = document.getElementById('navWishCount');
          if (badge) badge.textContent = data.count;
        })
        .catch(function () { form.submit(); });
    });
  });
})();
