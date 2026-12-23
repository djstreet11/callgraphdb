(function () {
  function save(id) {
    doAjax({ source: 'form', form: 'Order', event: 'Save', id: id }, function (r) {
      if (!r.ok) showError('Not saved');
    });
  }
  function total(id) {
    doAjax({ source: 'form', form: 'Order', event: 'Total', id: id }, function () {});
  }
  window.orderSave = save;
  window.orderTotal = total;
})();
