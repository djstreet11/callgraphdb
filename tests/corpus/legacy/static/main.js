// Classic script: its top-level names are globals for every page.
function doAjax(params, callback) {
  var xhr = new XMLHttpRequest();
  xhr.open('POST', '/index.php');
  xhr.onload = function () { callback(JSON.parse(xhr.responseText)); };
  xhr.send(JSON.stringify(params));
}
function showError(text) {
  alert(text);
}
