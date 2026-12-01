"""Upgrade from 19.0.1.1.x: give existing stores the new gift card product."""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        UPDATE zivo_shopify_instance
           SET gift_card_product_id = (
                   SELECT res_id FROM ir_model_data
                    WHERE module = 'zivoit_shopify_connector' AND name = 'product_gift_card'
               )
         WHERE gift_card_product_id IS NULL
        """
    )
    cr.execute("UPDATE zivo_shopify_instance SET import_order_tags = TRUE WHERE import_order_tags IS NULL")
    cr.execute("UPDATE zivo_shopify_instance SET auto_audit_orders = TRUE WHERE auto_audit_orders IS NULL")
    cr.execute("UPDATE zivo_shopify_instance SET audit_days = 7 WHERE audit_days IS NULL")
