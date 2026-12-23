from odoo import api, fields, models

from .tools import get_param, set_param


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    axl_default_quantity = fields.Integer('Labels per Product',
                                          help='Number of labels proposed for each product printed from the product '
                                               'list or form.')

    @api.model
    def get_values(self):
        values = super().get_values()
        values['axl_default_quantity'] = get_param(self.env, 'default_quantity')
        return values

    def set_values(self):
        super().set_values()
        set_param(self.env, 'default_quantity', str(max(self.axl_default_quantity, 0)))
