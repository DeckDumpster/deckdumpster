// box-form.js: the fields of a box, shared by the list page (New) and the box page (Edit).
function boxFieldsHtml() {
  return `
    <div class="form-group"><label for="f-name">Name *</label><input type="text" id="f-name" placeholder="My Bulk Box"></div>
    <div class="form-group"><label for="f-description">Description</label><textarea id="f-description" rows="2"></textarea></div>`;
}

function boxFormFill(box) {
  document.getElementById('f-name').value = box.name || '';
  document.getElementById('f-description').value = box.description || '';
}

function boxFormRead() {
  const text = id => document.getElementById(id).value.trim() || null;
  return { name: text('f-name'), description: text('f-description') };
}
