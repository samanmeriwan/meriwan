import logging

from markupsafe import Markup

from odoo import Command, models
from odoo.tools import file_open
from odoo.tools.binary import BinaryBytes

_logger = logging.getLogger(__name__)

MODULE = 'mariwan_config'

# Task 2.4: client chart of accounts ("Chart of Accounts - Meriwan Dubai.xlsx") on top of
# the default Odoo chart: (xmlid, code, name, account_type, reconcile). Landed Cost Clearing
# and Customer Advances are also needed by the landed cost and down payment flows.
MARIWAN_ACCOUNTS = [
    ('account_fixed_assets_furniture', '151100', 'Fixed Assets - Furniture', 'asset_fixed', False),
    ('account_landed_cost_clearing', '213000', 'Landed Cost Clearing', 'liability_current', True),
    ('account_customer_advances', '214000', 'Customer Advances', 'liability_current', True),
    ('account_utilities', '613000', 'Utilities Expense', 'expense', False),
    ('account_marketing', '614000', 'Marketing Expense', 'expense', False),
    ('account_travel', '615000', 'Travel Expense', 'expense', False),
    ('account_office_supplies', '616000', 'Office Supplies', 'expense', False),
    ('account_employee_expense', '617000', 'Employee Expense', 'expense', False),
    ('account_transportation', '618000', 'Transportation Expense', 'expense', False),
    ('account_shipping_clearing', '619000', 'Shipping and Clearing Expense', 'expense', False),
    ('account_pantry', '616100', 'Pantry Expense', 'expense', False),
]

# Default chart accounts the client did not ask for (not in "Chart of Accounts - Meriwan Dubai.xlsx")
# and that no Odoo feature in use needs. Archived (never deleted) as long as nothing is posted on them.
MARIWAN_UNUSED_ACCOUNTS = [
    '101000', '101300', '110400', '110500', '121200', '122000', '131000', '132000', '141000',
    '191000', '201000', '201100', '211100', '212000', '230100', '230200', '251000', '252000',
    '291000', '302000', '611000', '961000', '962000',
]

# Expense categories (Expenses app) -> expense account code: (xmlid, internal ref, name, account).
# Odoo's own categories are referenced by their xmlid; the client ones are created.
MARIWAN_EXPENSE_CATEGORIES = [
    ('hr_expense.expense_product_meal', 'FOOD', 'Meals', '617000'),
    ('hr_expense.expense_product_travel_accommodation', 'TRANS & ACC', 'Travel & Accommodation', '615000'),
    ('hr_expense.expense_product_mileage', 'MIL', 'Mileage', '618000'),
    ('hr_expense.expense_product_gift', 'GIFT', 'Gifts', '614000'),
    ('hr_expense.expense_product_communication', 'COMM', 'Communication', '613000'),
    ('hr_expense.product_product_no_cost', 'EXP_GEN', 'Expenses', '600000'),
    ('mariwan_config.expense_pantry', 'PANTRY', 'Pantry', '616100'),
    ('mariwan_config.expense_office_supplies', 'OFFICE', 'Office Supplies', '616000'),
    ('mariwan_config.expense_rent', 'RENT', 'Rent', '612000'),
    ('mariwan_config.expense_utilities', 'UTIL', 'Utilities', '613000'),
    ('mariwan_config.expense_transportation', 'TRANSPORT', 'Transportation', '618000'),
    ('mariwan_config.expense_shipping_clearing', 'SHIPPING', 'Shipping and Clearing', '619000'),
    ('mariwan_config.expense_marketing', 'MARKETING', 'Marketing', '614000'),
    ('mariwan_config.expense_employee', 'EMPLOYEE', 'Employee Expense', '617000'),
]

# Company-paid expenses: "Paid by Company" -> pay from one of these journals. The payment
# method posts straight to the journal's own bank / cash account, so the balance drops at once.
MARIWAN_EXPENSE_JOURNALS = [
    ('journal_bank_aed', 'payment_line_expense_bank_aed'),
    ('journal_cash', 'payment_line_expense_cash'),
    ('journal_petty_cash', 'payment_line_expense_petty_cash'),
]

# Default chart accounts renamed to the client names: code -> (xmlid, name)
MARIWAN_RENAMED_ACCOUNTS = {
    '101401': ('account_bank', 'Bank Account'),
    '110100': ('account_stock_valuation', 'Inventory'),
    '151000': ('account_fixed_assets_equipment', 'Fixed Assets - Equipment'),
    '301000': ('account_owner_equity', "Owner's Equity"),
    '400000': ('account_sales', 'Sales Revenue'),
    '612000': ('account_rent', 'Rent Expense'),
    '630000': ('account_salary', 'Salary Expense'),
    '600000': ('account_other_expense', 'Other Expense'),
}

# Task 8.1: landed cost types (xmlid, name, default split method)
MARIWAN_LANDED_COST_TYPES = [
    ('product_lc_freight', 'Ocean / Air Freight', 'by_current_cost_price'),
    ('product_lc_customs', 'Customs Duty', 'by_current_cost_price'),
    ('product_lc_clearing', 'Clearing Charges', 'by_current_cost_price'),
    ('product_lc_port', 'Port / Terminal Charges', 'by_quantity'),
    ('product_lc_transport', 'Inland Transportation', 'by_weight'),
    ('product_lc_insurance', 'Insurance', 'by_current_cost_price'),
    ('product_lc_other', 'Other Landed Cost', 'equal'),
]

# Task 3.3
# Task 3.3: client categories ("Categories and item details.xlsx")
MARIWAN_CATEGORIES = [
    ('categ_brake_pads', 'Brake Pads'),
    ('categ_brake_rotors', 'Brake Rotors'),
    ('categ_drum_brake_shoe', 'Drum Brake Shoe'),
    ('categ_brake_lines', 'Brake Lines'),
    ('categ_brake_fluid', 'Brake Fluid'),
    ('categ_callipers', 'Callipers'),
    ('categ_brake_wire_sensor', 'Brake Wire Sensor'),
    ('categ_big_brake_kit', 'Big Brake Upgrade Kit'),
]

MARIWAN_CURRENCIES = ['USD', 'EUR', 'CNY', 'GBP', 'INR', 'SAR']


class ResCompany(models.Model):
    _inherit = 'res.company'

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _mariwan_ref(self, xmlid):
        return self.env.ref(f'{MODULE}.{xmlid}', raise_if_not_found=False)

    def _mariwan_bind_xmlid(self, xmlid, record):
        if not self._mariwan_ref(xmlid):
            self.env['ir.model.data'].create({
                'module': MODULE,
                'name': xmlid,
                'model': record._name,
                'res_id': record.id,
                'noupdate': True,
            })
        return record

    def _mariwan_ensure(self, xmlid, model, vals, search_domain=None):
        """Return the record bound to ``xmlid``; create it (or adopt the record
        matching ``search_domain``) if missing. Never overwrites user changes."""
        record = self._mariwan_ref(xmlid)
        if record:
            return record
        Model = self.env[model].with_context(active_test=False)
        record = Model.search(search_domain, limit=1) if search_domain else Model
        if record:
            record.write(vals)
        else:
            record = Model.create(vals)
        return self._mariwan_bind_xmlid(xmlid, record)

    def _mariwan_account(self, code):
        self.ensure_one()
        return self.env['account.account'].with_company(self).search([
            ('code', '=', code), ('company_ids', 'in', self.id)], limit=1)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def _mariwan_apply_configuration(self):
        company = self.env.ref('base.main_company')
        company = company.with_company(company)
        _logger.info("Applying Mariwan configuration on %s", company.name)
        company._mariwan_setup_company()
        if not company.chart_template:
            _logger.warning("No chart of accounts loaded yet; accounting configuration skipped")
            return False
        company._mariwan_setup_chart()
        company._mariwan_setup_no_vat()
        company._mariwan_setup_accounts()
        company._mariwan_setup_journals()
        company._mariwan_setup_payment_methods()
        company._mariwan_setup_payment_accounts()
        company._mariwan_setup_currencies()
        company._mariwan_setup_reconcile_models()
        company._mariwan_setup_settings()
        company._mariwan_setup_warehouse()
        company._mariwan_setup_categories()
        company._mariwan_setup_cogs_account()
        company._mariwan_setup_landed_cost_types()
        company._mariwan_setup_pricelists()
        company._mariwan_setup_vendor_vat()
        company._mariwan_setup_expenses()
        return True

    def _mariwan_setup_expenses(self):
        """Client feedback (Dec 2026): only the client's accounts (unused default accounts archived,
        Pantry Expense added) and company-paid expenses paid from Bank (AED) / Cash / Petty Cash.
        Runs on install and upgrade; never archives an account with entries."""
        company = self.env.ref('base.main_company')
        company = company.with_company(company)
        if not company.chart_template:
            return False
        Account = self.env['account.account'].with_company(company)
        for xmlid, code, name, account_type, reconcile in MARIWAN_ACCOUNTS:
            if not company._mariwan_ref(xmlid):
                account = company._mariwan_account(code) or Account.create({
                    'code': code, 'name': name, 'account_type': account_type,
                    'reconcile': reconcile, 'company_ids': [Command.link(company.id)],
                })
                company._mariwan_bind_xmlid(xmlid, account)

        # Archive the default accounts the client does not use (kept if Odoo still points to them).
        referenced = set()
        for journal in self.env['account.journal'].with_context(active_test=False).search([('company_id', '=', company.id)]):
            referenced.update((journal.default_account_id | journal.suspense_account_id
                               | journal.profit_account_id | journal.loss_account_id).ids)
        unused = Account.search([('code', 'in', MARIWAN_UNUSED_ACCOUNTS), ('company_ids', 'in', company.id)])
        for account in unused.filtered(lambda a: not a.used and a.id not in referenced):
            try:
                with self.env.cr.savepoint():
                    account.active = False
            except Exception:  # noqa: BLE001 - an account Odoo still needs stays active
                _logger.info("Account %s kept active (still needed by Odoo)", account.code)

        # Journal entries one click away: Miscellaneous card (with "New Entry") on the Accounting
        # dashboard. Once only, so a card hidden later in Odoo stays hidden.
        params = self.env['ir.config_parameter'].sudo()
        misc = company._mariwan_ref('journal_misc')
        if misc and not params.get_bool('mariwan_config.misc_on_dashboard'):
            misc.show_on_dashboard = True
            params.set_bool('mariwan_config.misc_on_dashboard', True)

        # Client: dashboard in the order Invoices, Bills, Journal Entries, Bank, Cash, Petty Cash;
        # cards Meriwan does not use (empty sample journal, VAT returns) hidden. Once only.
        if not params.get_bool('mariwan_config.dashboard_order'):
            if misc and misc.name == 'Miscellaneous':
                misc.name = 'Journal Entries'
            for seq, xmlid in enumerate(('journal_customer_invoices', 'journal_vendor_bills', 'journal_misc',
                                         'journal_bank_aed', 'journal_cash', 'journal_petty_cash',
                                         'journal_bank_usd'), start=1):
                journal = company._mariwan_ref(xmlid)
                if journal:
                    journal.sequence = seq
            Journal = self.env['account.journal']
            for code in ('SAMPL_P', 'TAX'):
                journal = Journal.search([('company_id', '=', company.id), ('code', '=', code)])
                if journal and not self.env['account.move'].search_count([('journal_id', 'in', journal.ids)], limit=1):
                    journal.show_on_dashboard = False
            params.set_bool('mariwan_config.dashboard_order', True)

        # Client: suppliers, not vendors (dashboard card). Once only.
        bills = company._mariwan_ref('journal_vendor_bills')
        if bills and not params.get_bool('mariwan_config.supplier_names'):
            if bills.name == 'Vendor Bills':
                bills.name = 'Supplier Bills'
            params.set_bool('mariwan_config.supplier_names', True)

        # Expenses "Paid by Company": pay from Bank (AED) / Cash / Petty Cash, posted straight
        # to that bank / cash account so its balance drops at once.
        if 'company_expense_allowed_payment_method_line_ids' not in company._fields:
            return True
        manual_out = self.env.ref('account.account_payment_method_manual_out')
        lines = self.env['account.payment.method.line']
        for journal_xmlid, line_xmlid in MARIWAN_EXPENSE_JOURNALS:
            journal = company._mariwan_ref(journal_xmlid)
            if not journal or not journal.default_account_id:
                continue
            line = company._mariwan_ref(line_xmlid)
            if not line:
                line = self.env['account.payment.method.line'].create({
                    'name': 'Expense',
                    'journal_id': journal.id,
                    'payment_method_id': manual_out.id,
                    'payment_account_id': journal.default_account_id.id,
                })
                company._mariwan_bind_xmlid(line_xmlid, line)
            lines |= line
        if lines and not company.company_expense_allowed_payment_method_line_ids:
            company.company_expense_allowed_payment_method_line_ids = [Command.set(lines.ids)]

        # Expense categories, each posting to the client's own expense account
        # (only set where no account was chosen in Odoo).
        categ = self.env.ref('product.product_category_expenses', raise_if_not_found=False)
        Product = self.env['product.product'].with_context(active_test=False)
        for xmlid, ref, name, code in MARIWAN_EXPENSE_CATEGORIES:
            product = self.env.ref(xmlid, raise_if_not_found=False)
            if not product and xmlid.startswith(MODULE + '.'):
                product = Product.search([('default_code', '=', ref), ('can_be_expensed', '=', True)], limit=1) \
                    or Product.create({
                        'name': name, 'default_code': ref, 'type': 'service', 'can_be_expensed': True,
                        'sale_ok': False, 'purchase_ok': True, 'standard_price': 0.0, 'list_price': 0.0,
                        **({'categ_id': categ.id} if categ else {}),
                    })
                company._mariwan_bind_xmlid(xmlid.split('.', 1)[1], product)
            account = company._mariwan_account(code)
            if product and account:
                template = product.product_tmpl_id.with_company(company)
                if not template.property_account_expense_id:
                    template.property_account_expense_id = account
        return True

    def _mariwan_setup_vendor_vat(self):
        """Meriwan is not VAT registered (D3), but vendors may charge 5% UAE VAT on their bills.
        One purchase tax shows that VAT on the bill; with no tax account, Odoo posts the VAT
        amount to the bill line's own expense / stock account, so it is part of the cost
        (not recoverable). Never set as a default tax. Runs on install and upgrade."""
        company = self.env.ref('base.main_company').with_company(self.env.ref('base.main_company'))
        if not company.chart_template or company._mariwan_ref('tax_vendor_vat_5'):
            return True
        group = company._mariwan_ref('tax_group_vendor_vat') or self.env['account.tax.group'].create({
            'name': 'VAT 5% (not recoverable)', 'company_id': company.id,
            'country_id': company.account_fiscal_country_id.id,
        })
        company._mariwan_bind_xmlid('tax_group_vendor_vat', group)
        tax = self.env['account.tax'].create({
            'name': 'VAT 5% (not recoverable)',
            'invoice_label': 'VAT 5%',
            'description': 'Vendor VAT 5% added to the cost: Meriwan is not VAT registered.',
            'type_tax_use': 'purchase',
            'amount_type': 'percent',
            'amount': 5.0,
            'company_id': company.id,
            'country_id': company.account_fiscal_country_id.id,
            'tax_group_id': group.id,
        })
        company._mariwan_bind_xmlid('tax_vendor_vat_5', tax)
        return True

    def _mariwan_setup_pricelists(self):
        """Task 9.1: standard pricelists, selling price = cost x (1 + margin %),
        rounded to 0.05 AED. Change the margin on the rule (or add category
        rules) and every Order Form / quotation follows."""
        gcc = self.env.ref('base.gulf_cooperation_council', raise_if_not_found=False)
        for xmlid, name, margin in (
            ('pricelist_uae', 'UAE Market', 15.0),
            ('pricelist_gcc', 'GCC Market', 15.0),
        ):
            if self._mariwan_ref(xmlid):
                continue
            self._mariwan_ensure(xmlid, 'product.pricelist', {
                'name': name,
                'currency_id': self.currency_id.id,
                'company_id': self.id,
                'country_group_ids': [Command.set(gcc.ids)] if gcc and xmlid == 'pricelist_gcc' else [],
                'item_ids': [Command.create({
                    'applied_on': '3_global',
                    'base': 'standard_price',
                    'compute_price': 'markup',
                    'price_markup': margin,
                    'price_round': 0.05,
                })],
            }, [('name', '=', name)])
        uae = self._mariwan_ref('pricelist_uae')
        if uae:
            uae.sequence = 1
        default = self.env.ref('product.list0', raise_if_not_found=False)
        if default and default.currency_id != self.currency_id:
            default.currency_id = self.currency_id

    # ------------------------------------------------------------------
    # Phase 2 - Company & accounting
    # ------------------------------------------------------------------
    def _mariwan_setup_company(self):
        """Task 2.1: UAE company, AED, Asia/Dubai, fiscal year Jan-Dec."""
        uae = self.env.ref('base.ae')
        aed = self.env.ref('base.AED')
        aed.active = True
        vals = {
            'country_id': uae.id,
            'fiscalyear_last_month': '12',
            'fiscalyear_last_day': 31,
        }
        if self.currency_id != aed:
            vals['currency_id'] = aed.id
        self.write(vals)
        self._mariwan_setup_company_details()
        self.partner_id.tz = 'Asia/Dubai'
        self.env.ref('base.user_admin').tz = 'Asia/Dubai'
        price_precision = self.env.ref('product.decimal_price', raise_if_not_found=False)
        if price_precision:
            price_precision.digits = 2

    def _mariwan_setup_company_details(self):
        """Task 2.1: name, address, contacts and logo from the client's document templates.
        Only fills what is still empty / default, so values edited in Odoo are kept."""
        self = self or self.env.ref('base.main_company')
        if self.name in ('My Company', 'YourCompany', 'Mariwan Trading Ltd'):
            self.name = 'Meriwan Trading FZCO'
        defaults = {
            'street': 'Jafza One, Building BB1307',
            'street2': 'P.O. Box 18713',
            'city': 'Dubai',
            'phone': '+971 4 886 0799',
            'email': 'saman@meriwanltd.com',
            'website': 'www.meriwanltd.com',
        }
        self.write({field: value for field, value in defaults.items() if not self[field]})
        params = self.env['ir.config_parameter'].sudo()
        if not params.get_bool('mariwan_config.logo_installed'):
            # Once only: a logo uploaded later in Odoo is never overwritten.
            with file_open('mariwan_config/static/img/meriwan_logo.png', 'rb') as f:
                self.logo = BinaryBytes(f.read())
            params.set_bool('mariwan_config.logo_installed', True)
        if not self.company_details:
            # Standard "Company Details" block (Settings > Document Layout), printed on the documents.
            self.company_details = Markup(
                "<b>%s</b><br/>Jafza One, Building BB1307<br/>Dubai, United Arab Emirates<br/>"
                "P.O. BOX: 18713<br/><b>Phone:</b> +971 4 886 0799<br/><b>Mobile:</b> +971 50 604 5590<br/>"
                "<b>Website:</b> www.meriwanltd.com<br/><b>E-Mail:</b> saman@meriwanltd.com") % self.name
        return True

    def _mariwan_setup_chart(self):
        # The default (generic) chart is loaded by Odoo itself; only fix the fiscal country.
        self.account_fiscal_country_id = self.env.ref('base.ae')

    def _mariwan_setup_no_vat(self):
        """Task 2.3: no tax anywhere; tax can be added later by change request."""
        self.write({
            'vat': False,
            'account_sale_tax_id': False,
            'account_purchase_tax_id': False,
        })
        taxes = self.env['account.tax'].with_context(active_test=False).search([('company_id', '=', self.id)])
        used = self.env['account.move.line'].search([('tax_ids', 'in', taxes.ids)]).tax_ids
        products = self.env['product.template'].with_context(active_test=False).search([])
        products.write({'taxes_id': [Command.clear()], 'supplier_taxes_id': [Command.clear()]})
        (taxes - used).unlink()
        used.active = False
        self.env['account.fiscal.position'].search([('company_id', '=', self.id)]).active = False

    def _mariwan_setup_accounts(self):
        Account = self.env['account.account'].with_company(self)
        for code, (xmlid, name) in MARIWAN_RENAMED_ACCOUNTS.items():
            account = self._mariwan_ref(xmlid) or self._mariwan_account(code)
            if account:
                if not self._mariwan_ref(xmlid):
                    account.name = name
                self._mariwan_bind_xmlid(xmlid, account)
        for xmlid, code, name, account_type, reconcile in MARIWAN_ACCOUNTS:
            if self._mariwan_ref(xmlid):
                continue
            account = self._mariwan_account(code) or Account.create({
                'code': code,
                'name': name,
                'account_type': account_type,
                'reconcile': reconcile,
                'company_ids': [Command.link(self.id)],
            })
            self._mariwan_bind_xmlid(xmlid, account)

        customer_adv = self._mariwan_ref('account_customer_advances')
        vals = {
            'cost_method': 'average',
            'inventory_valuation': 'real_time',
            'account_use_credit_limit': True,
        }
        if customer_adv and 'downpayment_account_id' in self._fields:
            vals['downpayment_account_id'] = customer_adv.id
        self.write(vals)

    def _mariwan_setup_journals(self):
        """Task 2.5: journals, codes and currencies."""
        Journal = self.env['account.journal'].with_company(self)
        usd = self.env.ref('base.USD')
        usd.active = True

        def adopt(xmlid, jtype, name, code, extra=None):
            journal = self._mariwan_ref(xmlid)
            if journal:
                return journal
            journal = Journal.search([('company_id', '=', self.id), ('code', '=', code)], limit=1)
            vals = {'name': name, 'code': code, **(extra or {})}
            if journal:
                journal.write(vals)
            else:
                journal = Journal.create({'type': jtype, 'company_id': self.id, **vals})
            return self._mariwan_bind_xmlid(xmlid, journal)

        adopt('journal_customer_invoices', 'sale', 'Customer Invoices', 'INV')
        adopt('journal_vendor_bills', 'purchase', 'Vendor Bills', 'BILL')
        adopt('journal_bank_aed', 'bank', 'Bank (AED)', 'BNK1')
        adopt('journal_bank_usd', 'bank', 'Bank (USD)', 'BNK2', {'currency_id': usd.id})
        adopt('journal_cash', 'cash', 'Cash', 'CSH1')
        adopt('journal_petty_cash', 'cash', 'Petty Cash', 'PCSH')
        stock_journal = adopt('journal_inventory_valuation', 'general', 'Inventory Valuation', 'STJ')
        lc_journal = adopt('journal_landed_cost', 'general', 'Landed Cost', 'LC')
        adopt('journal_misc', 'general', 'Miscellaneous', 'MISC')
        self.write({
            'account_stock_journal_id': stock_journal.id,
            'lc_journal_id': lc_journal.id,
        })

    def _mariwan_setup_payment_methods(self):
        """Task 2.6: Cash, Bank Transfer, Cheque, Card."""
        manual_in = self.env.ref('account.account_payment_method_manual_in')
        manual_out = self.env.ref('account.account_payment_method_manual_out')
        for xmlid in ('journal_bank_aed', 'journal_bank_usd'):
            journal = self._mariwan_ref(xmlid)
            if not journal:
                continue
            for method, names in ((manual_in, journal.inbound_payment_method_line_ids),
                                  (manual_out, journal.outbound_payment_method_line_ids)):
                existing = set(names.mapped('name'))
                field = 'inbound_payment_method_line_ids' if method == manual_in else 'outbound_payment_method_line_ids'
                commands = [
                    Command.create({'name': name, 'payment_method_id': method.id})
                    for name in ('Bank Transfer', 'Cheque', 'Card') if name not in existing
                ]
                if commands:
                    journal.write({field: commands})

    def _mariwan_setup_payment_accounts(self):
        """Tasks 2.6 / 2.9: outstanding accounts on the bank / cash payment methods. Without them Odoo creates
        payments with no journal entry, so they never reduce the invoice. Fills empty ones only."""
        self = self or self.env.ref('base.main_company')
        chart = self.env['account.chart.template'].with_company(self)
        for field, xmlid in (('inbound_payment_method_line_ids', 'account_journal_payment_debit_account_id'),
                             ('outbound_payment_method_line_ids', 'account_journal_payment_credit_account_id')):
            account = chart.ref(xmlid, raise_if_not_found=False)
            for journal_xmlid in ('journal_bank_aed', 'journal_bank_usd', 'journal_cash', 'journal_petty_cash'):
                journal = self._mariwan_ref(journal_xmlid)
                if account and journal:
                    journal[field].filtered(lambda line: not line.payment_account_id).payment_account_id = account
        return True

    def _mariwan_setup_currencies(self):
        """Task 2.8: vendor currencies with daily live rates (CBUAE provider)."""
        currencies = self.env['res.currency'].with_context(active_test=False).search([('name', 'in', MARIWAN_CURRENCIES)])
        currencies.active = True
        if 'currency_interval_unit' in self._fields:
            self.currency_interval_unit = 'daily'
        if hasattr(self, 'update_currency_rates'):
            # Load today's CBUAE rates now instead of waiting for the daily job.
            try:
                with self.env.cr.savepoint():
                    self.update_currency_rates()
            except Exception:  # noqa: BLE001 - offline install must not fail
                _logger.warning("Could not fetch currency rates now; the daily update will retry.", exc_info=True)

    def _mariwan_setup_reconcile_models(self):
        """Task 2.9: Bank Fees / Internal Transfers models are Odoo defaults; add the advance ones."""
        bank_journals = self.env['account.journal'].search([('company_id', '=', self.id), ('type', 'in', ('bank', 'cash'))])
        models_def = [
            ('reco_customer_advance', 'Customer Receipt (Advance)', 'advance', self._mariwan_ref('account_customer_advances')),
        ]
        for xmlid, name, label, account in models_def:
            if self._mariwan_ref(xmlid) or not account:
                continue
            self._mariwan_ensure(xmlid, 'account.reconcile.model', {
                'name': name,
                'company_id': self.id,
                'trigger': 'manual',
                'match_journal_ids': [Command.set(bank_journals.ids)],
                'match_label': 'contains',
                'match_label_param': label,
                'line_ids': [Command.create({
                    'account_id': account.id,
                    'amount_type': 'percentage',
                    'amount_string': '100',
                    'label': name,
                })],
            })

    def _mariwan_setup_settings(self):
        """Tasks 2.2, 2.7, 3.4, 3.5, 7.4, 10.4: features via the settings wizard."""
        Settings = self.env['res.config.settings'].with_company(self)
        wanted = {
            'group_multi_currency': True,
            'group_uom': True,
            'group_product_variant': True,
            'group_stock_multi_locations': True,
            'group_stock_production_lot': True,
            'group_lot_on_delivery_slip': True,
            'group_expiry_date_on_delivery_slip': True,
            'group_stock_sign_delivery': True,
            'group_sale_delivery_address': True,
            'group_product_pricelist': True,
            'account_use_credit_limit': True,
            'po_order_approval': True,
            'po_double_validation_amount': 0.0,
        }
        settings = Settings.create({k: v for k, v in wanted.items() if k in Settings._fields})
        settings.execute()
        self.write({'po_double_validation': 'two_step', 'po_double_validation_amount': 0.0})

    # ------------------------------------------------------------------
    # Phase 3 - Inventory
    # ------------------------------------------------------------------
    def _mariwan_setup_warehouse(self):
        """Tasks 3.1 / 3.2: main warehouse, locations, reservation at confirmation."""
        warehouse = self._mariwan_ref('warehouse_main')
        if not warehouse:
            warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.id)], limit=1)
            if warehouse:
                warehouse.write({'name': 'Mariwan UAE Warehouse', 'code': 'MRW'})
                self._mariwan_bind_xmlid('warehouse_main', warehouse)
        if not warehouse:
            return
        warehouse.partner_id = self.partner_id
        Location = self.env['stock.location']
        for xmlid, name, parent in (
            ('location_receiving', 'Receiving / Inbound', warehouse.view_location_id),
            ('location_quality_hold', 'Quality Hold', warehouse.view_location_id),
            ('location_damaged', 'Damaged', warehouse.view_location_id),
        ):
            self._mariwan_ensure(xmlid, 'stock.location', {
                'name': name, 'usage': 'internal', 'location_id': parent.id, 'company_id': self.id,
            }, [('name', '=', name), ('location_id', '=', parent.id)])
        scrap = Location.search([('company_id', '=', self.id), ('usage', '=', 'inventory'),
                                 ('name', 'ilike', 'scrap')], limit=1)
        if scrap:
            self._mariwan_bind_xmlid('location_scrap', scrap)
        warehouse.out_type_id.reservation_method = 'at_confirm'
        # Drop shipping route active, Buy route never selected by default (manual POs only).
        dropship_route = self.env.ref('stock_dropshipping.route_drop_shipping', raise_if_not_found=False)
        if dropship_route:
            dropship_route.active = True
        mto = self.env.ref('stock.route_warehouse0_mto', raise_if_not_found=False)
        if mto:
            mto.active = False

    def _mariwan_setup_categories(self):
        """Task 3.3: categories; costing (AVCO), perpetual valuation and accounts
        come from the company defaults set in _mariwan_setup_accounts."""
        for xmlid, name in MARIWAN_CATEGORIES:
            self._mariwan_ensure(xmlid, 'product.category', {'name': name}, [('name', '=', name)])
        clearing = self._mariwan_ref('account_landed_cost_clearing')
        categ = self._mariwan_ensure('categ_landed_costs', 'product.category',
                                     {'name': 'Landed Costs'}, [('name', '=', 'Landed Costs')])
        categ.with_company(self).property_account_expense_categ_id = clearing

    def _mariwan_setup_cogs_account(self):
        """Task 2.4 / 3.3: cost of goods sold posts to the client's Cost of Goods Sold account
        (the default chart uses 600000, renamed Other Expense). Runs on install and upgrade."""
        self = self or self.env.ref('base.main_company')
        cogs = self._mariwan_ref('account_cogs') or self._mariwan_account('500000')
        if not cogs:
            return False
        self._mariwan_bind_xmlid('account_cogs', cogs)
        other_expense = self._mariwan_ref('account_other_expense')
        # Stocked goods only: the Expenses / Services categories keep the company default expense account.
        categs = [self._mariwan_ref(xmlid) for xmlid, _name in MARIWAN_CATEGORIES]
        categs.append(self.env.ref('product.product_category_goods', raise_if_not_found=False))
        for categ in filter(None, categs):
            categ = categ.with_company(self)
            if categ.property_account_expense_categ_id in (other_expense, self.env['account.account']):
                categ.property_account_expense_categ_id = cogs
        return True

    def _mariwan_setup_landed_cost_types(self):
        """Task 8.1: landed cost types post to Landed Cost Clearing."""
        categ = self._mariwan_ref('categ_landed_costs')
        clearing = self._mariwan_ref('account_landed_cost_clearing')
        for xmlid, name, split in MARIWAN_LANDED_COST_TYPES:
            product = self._mariwan_ensure(xmlid, 'product.product', {
                'name': name,
                'type': 'service',
                'landed_cost_ok': True,
                'split_method_landed_cost': split,
                'categ_id': categ.id,
                'purchase_ok': True,
                'sale_ok': False,
                'standard_price': 0.0,
                'list_price': 0.0,
            }, [('name', '=', name), ('landed_cost_ok', '=', True)])
            product.product_tmpl_id.with_company(self).property_account_expense_id = clearing
