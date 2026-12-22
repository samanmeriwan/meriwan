from odoo import api, models

# Client: Meriwan has suppliers, not vendors. Screen wording only (labels, menus, buttons);
# technical names, imports and printed documents are unchanged.
_WORDS = (('Vendors', 'Suppliers'), ('Vendor', 'Supplier'), ('vendors', 'suppliers'), ('vendor', 'supplier'))


def _supplier(text):
    if not isinstance(text, str) or 'endor' not in text:
        return text
    for old, new in _WORDS:
        text = text.replace(old, new)
    return text


class Base(models.AbstractModel):
    _inherit = 'base'

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        res = super().fields_get(allfields, attributes)
        if self.env.context.get('mariwan_raw_labels'):
            return res
        for desc in res.values():
            for key in ('string', 'help'):
                if key in desc:
                    desc[key] = _supplier(desc[key])
            if isinstance(desc.get('selection'), (list, tuple)):
                desc['selection'] = [(value, _supplier(label)) for value, label in desc['selection']]
        return res

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        for node in arch.iter():
            if not isinstance(node.tag, str):
                continue
            for attr in ('string', 'placeholder', 'help', 'confirm'):
                if node.get(attr):
                    node.set(attr, _supplier(node.get(attr)))
            node.text = _supplier(node.text)
            node.tail = _supplier(node.tail)
        return arch, view


class BaseImport(models.TransientModel):
    _inherit = 'base_import.import'

    # Import files keep matching the original column names (e.g. "Vendors/Vendor").
    def parse_preview(self, options, count=10):
        return super(BaseImport, self.with_context(mariwan_raw_labels=True)).parse_preview(options, count=count)

    def execute_import(self, fields, columns, options, dryrun=False):
        return super(BaseImport, self.with_context(mariwan_raw_labels=True)).execute_import(
            fields, columns, options, dryrun=dryrun)
