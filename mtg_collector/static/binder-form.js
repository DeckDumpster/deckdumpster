// binder-form.js: the fields of a binder, shared by the list page (New) and the binder page (Edit).
function binderFieldsHtml() {
  return `
    <div class="form-group"><label for="f-name">Name *</label><input type="text" id="f-name" placeholder="My Trade Binder"></div>
    <div class="form-group"><label for="f-description">Description</label><textarea id="f-description" rows="2"></textarea></div>
    <div class="form-group"><label for="f-color">Color</label><input type="text" id="f-color" placeholder="e.g. blue, black ultra pro"></div>
    <div class="form-group"><label for="f-type">Binder Type</label><select id="f-type">
      <option value="">-- None --</option>
      <option value="9-pocket">9-Pocket</option>
      <option value="4-pocket">4-Pocket</option>
      <option value="side-loading">Side-Loading</option>
    </select></div>
    <div class="form-group"><label for="f-location">Storage Location</label><input type="text" id="f-location" placeholder="e.g. bookshelf, top row"></div>`;
}

function binderFormFill(binder) {
  document.getElementById('f-name').value = binder.name || '';
  document.getElementById('f-description').value = binder.description || '';
  document.getElementById('f-color').value = binder.color || '';
  document.getElementById('f-type').value = binder.binder_type || '';
  document.getElementById('f-location').value = binder.storage_location || '';
}

function binderFormRead() {
  const text = id => document.getElementById(id).value.trim() || null;
  return {
    name: text('f-name'),
    description: text('f-description'),
    color: text('f-color'),
    binder_type: text('f-type'),
    storage_location: text('f-location'),
  };
}
