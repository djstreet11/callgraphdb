Ext.define('Legacy.view.OrderGrid', {
  extend: 'Ext.grid.Panel',
  alias: 'widget.ordergrid',
  initComponent: function () {
    this.callParent(arguments);
    this.refresh();
  },
  refresh: function () {
    this.getStore().load();
  }
});
Ext.define('Legacy.view.OrderWindow', {
  extend: 'Ext.window.Window',
  items: [{ xtype: 'ordergrid' }],
  open: function () {
    Ext.create('Legacy.view.OrderGrid').refresh();
  }
});
