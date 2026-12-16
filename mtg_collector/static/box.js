// /boxes/:id: the shared container page.
containerPage({
  kind: 'box',
  form: { html: boxFieldsHtml, fill: boxFormFill, read: boxFormRead },
  columns: ['name', 'type', 'mana', 'set', 'cn', 'fin', 'price'],
  ownColumns: {
    fin: {
      label: 'Finish', w: '64px', wide: true, nosort: true,
      cell: c => (c.finish === 'nonfoil' ? '<span class="muted">Non-foil</span>' : c.finish === 'foil' ? 'Foil' : 'Etched'),
    },
  },
});
