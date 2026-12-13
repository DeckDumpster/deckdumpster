// /boxes/:id: the shared container page.
containerPage({
  kind: 'box',
  form: { html: boxFieldsHtml, fill: boxFormFill, read: boxFormRead },
  meta: b => [['Notes', b.description]],
});
