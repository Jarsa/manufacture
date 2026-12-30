# Copyright 2017-18 ForgeFlow S.L.
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, TransactionCase, new_test_user
from odoo.tools import mute_logger


class TestMrpRequest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.production_model = cls.env["mrp.production"]
        cls.request_model = cls.env["mrp.request"]
        cls.wiz_model = cls.env["mrp.request.create.mo"]
        cls.wiz_line_model = cls.env["mrp.request.create.mo.line"]
        cls.bom_model = cls.env["mrp.bom"]
        cls.boml_model = cls.env["mrp.bom.line"]
        cls.rule_model = cls.env["stock.rule"]
        cls.product_model = cls.env["product.product"]

        cls.company = cls.env.company
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.route_manuf = cls.env.ref("mrp.route_warehouse0_manufacture")
        cls.route_buy = cls.env.ref("purchase_stock.route_warehouse0_buy")
        # These routes are not selectable on products by default.
        (cls.route_manuf + cls.route_buy).product_selectable = True

        cls.component = cls.product_model.create(
            {"name": "Test component", "is_storable": True}
        )
        cls.product = cls.product_model.create(
            {
                "name": "Test Product",
                "is_storable": True,
                "mrp_request": True,
                "route_ids": [(6, 0, cls.route_manuf.ids)],
            }
        )
        cls.bom = cls._create_bom(cls.product)
        cls.product_no_bom = cls.product_model.create(
            {
                "name": "Test Product without BoM",
                "is_storable": True,
                "mrp_request": True,
                "route_ids": [(6, 0, cls.route_manuf.ids)],
            }
        )
        cls.product_orderpoint = cls.product_model.create(
            {
                "name": "Test Product for orderpoint",
                "is_storable": True,
                "mrp_request": True,
                "route_ids": [(6, 0, cls.route_manuf.ids)],
            }
        )
        cls._create_bom(cls.product_orderpoint)
        cls.product_route_buy = cls.product_model.create(
            {
                "name": "Test Product route buy",
                "is_storable": True,
                "route_ids": [(6, 0, cls.route_buy.ids)],
            }
        )
        cls._create_bom(cls.product_route_buy)

        cls.orderpoint = cls.env["stock.warehouse.orderpoint"].create(
            {
                "warehouse_id": cls.warehouse.id,
                "location_id": cls.warehouse.lot_stock_id.id,
                "product_id": cls.product_orderpoint.id,
                "product_min_qty": 10.0,
                "product_max_qty": 50.0,
            }
        )
        cls.test_user = new_test_user(cls.env, "test")
        cls.request_user = new_test_user(
            cls.env,
            "request_user",
            "mrp_request.group_mrp_request_user,mrp.group_mrp_user",
        )
        cls.request_manager = new_test_user(
            cls.env,
            "request_manager",
            "mrp_request.group_mrp_request_manager,mrp.group_mrp_user",
        )
        # Products/BoMs are created while the registry is loading (at_install):
        # make sure pending values reach the DB and the cache is consistent.
        cls.env.flush_all()
        cls.env.invalidate_all()

    @classmethod
    def _create_bom(cls, product):
        bom = cls.bom_model.create(
            {
                "product_id": product.id,
                "product_tmpl_id": product.product_tmpl_id.id,
                "uom_id": product.uom_id.id,
                "product_qty": 1.0,
                "type": "normal",
            }
        )
        cls.boml_model.create(
            {
                "bom_id": bom.id,
                "product_id": cls.component.id,
                "product_qty": 1.0,
            }
        )
        return bom

    def procure(self, product, qty=4.0):
        values = {
            "date_planned": fields.Datetime.now(),
            "warehouse_id": self.warehouse,
        }
        self.rule_model.run(
            [
                self.rule_model.Procurement(
                    product,
                    qty,
                    product.uom_id,
                    self.stock_loc,
                    "TEST",
                    "TEST",
                    self.company,
                    values,
                )
            ]
        )
        return True

    def _get_request(self, product):
        return self.request_model.search([("product_id", "=", product.id)])

    def test_01_manufacture_request(self):
        """Tests manufacture request workflow."""
        self.procure(self.product)
        request = self._get_request(self.product)
        self.assertEqual(len(request), 1)
        self.assertEqual(request.state, "to_approve")
        self.assertEqual(request.origin, "TEST")
        request.button_draft()
        request.button_to_approve()
        request.button_approved()
        self.assertEqual(request.pending_qty, 4.0)
        # Non-admin users cannot read ir.actions.act_window records
        wiz = (
            self.wiz_model.with_user(self.request_user)
            .with_context(active_ids=request.ids, active_model="mrp.request")
            .create({})
        )
        wiz.compute_product_line_ids()
        self.assertTrue(wiz.product_line_ids)
        self.assertEqual(wiz.product_line_ids.bottle_neck_factor, 0.0)
        wiz.mo_qty = 4.0
        wiz.create_mo()
        mo = self.production_model.search([("mrp_request_id", "=", request.id)])
        self.assertTrue(mo, "No MO created.")
        self.assertEqual(request.mrp_production_count, 1)
        request.with_user(self.request_user).action_view_mrp_productions()
        self.assertEqual(request.pending_qty, 4.0)
        action = request.action_view_mrp_productions()
        self.assertEqual(action["res_id"], mo.id)
        request.button_done()
        self.assertEqual(request.state, "done")

    def test_02_assignation(self):
        """Tests assignation of manufacturing requests."""
        request = self.request_model.create(
            {
                "assigned_to": self.test_user.id,
                "product_id": self.product.id,
                "product_qty": 5.0,
                "bom_id": self.bom.id,
            }
        )
        self.assertNotEqual(request.name, "/")
        self.assertIn(
            self.test_user.partner_id, request.message_follower_ids.partner_id
        )
        self.bom.picking_type_id = self.warehouse.manu_type_id
        request._onchange_product_id()
        self.assertEqual(
            request.bom_id.product_tmpl_id,
            self.product.product_tmpl_id,
            "Wrong Bill of Materials.",
        )
        self.assertEqual(request.picking_type_id, self.warehouse.manu_type_id)
        request._onchange_picking_type_id()
        self.assertEqual(
            request.location_src_id,
            self.warehouse.manu_type_id.default_location_src_id,
        )
        request.write({"assigned_to": self.env.user.id})
        self.assertIn(self.env.user.partner_id, request.message_follower_ids.partner_id)
        request2 = request.copy()
        self.assertNotEqual(request2.name, request.name)
        # Multiple requests: the action opens the list view.
        request.mrp_production_ids = self.production_model.create(
            [
                {"product_id": self.product.id, "bom_id": self.bom.id},
                {"product_id": self.product.id, "bom_id": self.bom.id},
            ]
        )
        action = request.action_view_mrp_productions()
        self.assertIn(("id", "in", request.mrp_production_ids.ids), action["domain"])

    def test_03_substract_qty_from_orderpoint(self):
        """Quantity in Manufacturing Requests should be considered by
        orderpoints."""
        self.assertFalse(self._get_request(self.product_orderpoint))
        with mute_logger("odoo.addons.stock.models.stock_rule"):
            self.rule_model.run_scheduler()
        request = self._get_request(self.product_orderpoint)
        self.assertEqual(len(request), 1)
        self.assertEqual(request.orderpoint_id, self.orderpoint)
        qty_in_progress = self.orderpoint._quantity_in_progress()
        self.assertEqual(qty_in_progress[self.orderpoint.id], request.pending_qty)
        # Running again the scheduler should not generate a new MR.
        with mute_logger("odoo.addons.stock.models.stock_rule"):
            self.rule_model.run_scheduler()
        request = self._get_request(self.product_orderpoint)
        self.assertEqual(len(request), 1)

    def test_qty_to_order_after_replenish(self):
        """Ordering twice from the replenishment does not create two requests."""
        self.assertEqual(self.orderpoint.qty_to_order, 50.0)
        self.orderpoint.action_replenish()
        request = self._get_request(self.product_orderpoint)
        self.assertEqual(request.product_qty, 50.0)
        self.assertFalse(self.orderpoint.qty_to_order)
        # The second click is another transaction, with an empty cache
        self.env.invalidate_all()
        self.orderpoint.action_replenish()
        self.assertEqual(self._get_request(self.product_orderpoint), request)
        request.button_cancel()
        self.assertEqual(self.orderpoint.qty_to_order, 50.0)

    def test_04_raise_errors(self):
        """Tests user errors raising properly."""
        with self.assertRaises(UserError):
            # No Bill of Materials:
            self.procure(self.product_no_bom)
        with self.assertRaises(UserError):
            # No Bill of Materials, direct call:
            self.route_manuf.rule_ids[0]._run_production_request(
                self.product_no_bom,
                1.0,
                self.product_no_bom.uom_id,
                self.stock_loc,
                "TEST",
                "TEST",
                self.company,
                {
                    "date_planned": fields.Datetime.now(),
                    "warehouse_id": self.warehouse,
                },
            )
        self.procure(self.product)
        request = self._get_request(self.product)
        request.button_approved()
        wiz = self.wiz_model.with_context(
            active_ids=request.ids, active_model="mrp.request"
        ).create({})
        wiz.compute_product_line_ids()
        wiz.mo_qty = 4.0
        wiz.create_mo()
        self.production_model.search(
            [("mrp_request_id", "=", request.id)]
        ).action_confirm()
        with self.assertRaises(UserError):
            # MOs not cancelled:
            request.button_draft()
        request.button_done()
        with self.assertRaises(UserError):
            # Done requests cannot be rejected:
            request.button_cancel()
        with self.assertRaises(UserError):
            # Wizard needs active_ids in context:
            self.wiz_model.create({})

    def test_04_bis_no_request_needed(self):
        """Products without the flag keep the standard manufacture flow."""
        product_plain = self.product_model.create(
            {
                "name": "Test Product plain MO",
                "is_storable": True,
                "route_ids": [(6, 0, self.route_manuf.ids)],
            }
        )
        self._create_bom(product_plain)
        self.procure(product_plain)
        self.assertFalse(self._get_request(product_plain))
        self.assertTrue(
            self.production_model.search([("product_id", "=", product_plain.id)])
        )

    def test_05_route_flag_buy(self):
        """A route flagged to generate MRs diverts buy procurements."""
        self.route_buy.mrp_request = True
        self.procure(self.product_route_buy)
        request = self._get_request(self.product_route_buy)
        self.assertEqual(len(request), 1)
        # The picking type falls back to the manufacturing operation type.
        self.assertEqual(request.picking_type_id, self.warehouse.manu_type_id)
        self.assertFalse(
            self.env["purchase.order.line"].search(
                [("product_id", "=", self.product_route_buy.id)]
            )
        )

    def test_05_bis_extra_mo_vals(self):
        """MO values added by other modules (e.g. sale_line_id from
        sale_mrp) that do not exist on the request are dropped."""
        stock_rule_cls = type(self.rule_model)
        prepare_mo_vals = stock_rule_cls._prepare_mo_vals

        def _prepare_mo_vals(rule, *args):
            return dict(prepare_mo_vals(rule, *args), sale_line_id=1)

        with patch.object(stock_rule_cls, "_prepare_mo_vals", _prepare_mo_vals):
            self.procure(self.product)
        self.assertEqual(len(self._get_request(self.product)), 1)

    def test_06_mto_chain(self):
        """MRs created to fulfill a MO keep the link with the destination
        moves and propagate it to the created MOs."""
        bom_finished = self._create_bom(
            self.product_model.create({"name": "Test finished", "is_storable": True})
        )
        self.boml_model.create(
            {
                "bom_id": bom_finished.id,
                "product_id": self.product.id,
                "product_qty": 1.0,
            }
        )
        mo_parent = self.production_model.create(
            {
                "product_id": bom_finished.product_id.id,
                "bom_id": bom_finished.id,
                "product_qty": 2.0,
            }
        )
        mo_parent.action_confirm()
        move_dest = mo_parent.move_raw_ids.filtered(
            lambda m: m.product_id == self.product
        )
        rule = self.route_manuf.rule_ids[0]
        values = {
            "date_planned": fields.Datetime.now(),
            "warehouse_id": self.warehouse,
            "orderpoint_id": self.orderpoint,
            "move_dest_ids": move_dest,
        }
        rule._run_production_request(
            self.product,
            2.0,
            self.product.uom_id,
            self.stock_loc,
            "TEST/MTO",
            "TEST/MTO",
            self.company,
            values,
        )
        request = self._get_request(self.product)
        self.assertEqual(request.move_dest_ids, move_dest)
        request.button_approved()
        request.reference_ids = mo_parent.reference_ids
        wiz = self.wiz_model.with_context(
            active_ids=request.ids, active_model="mrp.request"
        ).create({})
        wiz.compute_product_line_ids()
        wiz.mo_qty = 2.0
        wiz.create_mo()
        mo = self.production_model.search([("mrp_request_id", "=", request.id)])
        finished_move = mo.move_finished_ids.filtered(
            lambda m: m.product_id == self.product
        )
        self.assertIn(move_dest, finished_move.move_dest_ids)
        self.assertFalse(finished_move.propagate_cancel)
        mo.action_cancel()
        request.button_cancel()
        self.assertEqual(request.state, "cancel")
        self.assertEqual(move_dest.state, "cancel")
        request.button_draft()
        self.assertEqual(request.state, "draft")

    def test_07_forecasted_report(self):
        """Confirmed MRs are reported as incoming quantity in the
        forecasted report."""
        self.procure(self.product)
        request = self._get_request(self.product)
        wh_location_ids = (
            self.env["stock.location"]
            .search([("id", "child_of", self.warehouse.view_location_id.id)])
            .ids
        )
        report = self.env["stock.forecasted_product_product"]
        res = report._get_report_header([], self.product.ids, wh_location_ids)
        self.assertEqual(
            res["product"][self.product.id]["mrp_request_qty"]["in"],
            request.pending_qty,
        )

    def test_08_forecast_graph(self):
        """Confirmed MRs are shown as forecasted receipts in the
        forecasted inventory graph."""
        self.procure(self.product)
        request = self._get_request(self.product)
        self.env.flush_all()
        report = self.env["report.stock.quantity"]
        rows_in = report.search(
            [("product_id", "=", self.product.id), ("state", "=", "in")]
        )
        self.assertEqual(sum(rows_in.mapped("product_qty")), request.pending_qty)
        rows_forecast = report.search(
            [
                ("product_id", "=", self.product.id),
                ("state", "=", "forecast"),
                ("date", "=", fields.Date.today()),
            ]
        )
        self.assertEqual(sum(rows_forecast.mapped("product_qty")), request.pending_qty)
        # Cancelled requests are not considered anymore.
        request.button_cancel()
        self.env.flush_all()
        self.assertFalse(
            report.search([("product_id", "=", self.product.id), ("state", "=", "in")])
        )

    def test_09_wizard_line_computes(self):
        """Wizard line computes handle zero quantities."""
        line = self.wiz_line_model.create(
            {
                "product_id": self.component.id,
                "product_qty": 0.0,
                "product_uom_id": self.component.uom_id.id,
                "location_id": self.stock_loc.id,
            }
        )
        self.assertEqual(line.bottle_neck_factor, 0.0)
        self.assertEqual(line.available_qty, 0.0)

    def test_10_uom(self):
        """The request is created in the unit of measure of the BoM and the
        quantities are converted all the way down to the MO."""
        uom_dozen = self.env.ref("uom.product_uom_dozen")
        uom_unit = self.product.uom_id
        self.bom.uom_id = uom_dozen
        self.procure(self.product, qty=24.0)
        request = self._get_request(self.product)
        self.assertEqual(request.product_uom_id, uom_dozen)
        self.assertEqual(request.product_qty, 2.0)
        # Orderpoints and the forecast work in the unit of the product.
        self.orderpoint.product_id = self.product
        request.orderpoint_id = self.orderpoint
        qty_in_progress = self.orderpoint._quantity_in_progress()
        self.assertEqual(qty_in_progress[self.orderpoint.id], 24.0)
        self.env.flush_all()
        rows_in = self.env["report.stock.quantity"].search(
            [("product_id", "=", self.product.id), ("state", "=", "in")]
        )
        self.assertEqual(sum(rows_in.mapped("product_qty")), 24.0)
        # The wizard proposes the components in the unit of the BoM line.
        request.button_approved()
        wiz = self.wiz_model.with_context(
            active_ids=request.ids, active_model="mrp.request"
        ).create({})
        wiz.compute_product_line_ids()
        self.assertEqual(wiz.product_line_ids.product_uom_id, uom_unit)
        self.assertEqual(wiz.product_line_ids.product_qty, 2.0)
        wiz.mo_qty = 2.0
        wiz.create_mo()
        mo = request.mrp_production_ids
        self.assertEqual(mo.uom_id, uom_dozen)
        self.assertEqual(mo.product_uom_qty, 24.0)

    def test_11_user_flow(self):
        """Full flow through the forms with the users of each group."""
        self.env["stock.quant"]._update_available_quantity(
            self.component, self.stock_loc, 3.0
        )
        with Form(self.request_model.with_user(self.request_user)) as form:
            form.product_id = self.product
            form.product_qty = 6.0
            form.assigned_to = self.request_manager
        request = form.save()
        self.assertEqual(request.requested_by, self.request_user)
        self.assertEqual(request.bom_id, self.bom)
        self.assertEqual(request.product_uom_id, self.product.uom_id)
        request.button_to_approve()
        request.with_user(self.request_manager).button_approved()
        # The components reserved by the first MO are not free for the second.
        for user, free_qty, qty, pending in (
            (self.request_user, 3.0, 3.0, 3.0),
            (self.request_manager, 0.0, 2.0, 1.0),
        ):
            wiz_form = Form(
                self.wiz_model.with_user(user).with_context(
                    active_ids=request.ids, active_model="mrp.request"
                )
            )
            wiz = wiz_form.save()
            wiz.compute_product_line_ids()
            self.assertEqual(wiz.product_line_ids.available_qty, free_qty)
            with Form(wiz) as wiz_form:
                self.assertEqual(wiz_form.mo_qty, free_qty)
                wiz_form.mo_qty = qty
            action = wiz.create_mo()
            mo = self.production_model.with_user(user).browse(action["res_id"])
            self.assertEqual(mo.mrp_request_id, request)
            self.assertEqual(mo.product_qty, qty)
            self.assertEqual(mo.date_start, request.date_start)
            mo.action_confirm()
            self.assertEqual(request.pending_qty, pending)
        self.assertEqual(request.manufactured_qty, 5.0)
        request.with_user(self.request_manager).button_done()
        self.assertEqual(request.state, "done")

    def test_12_access_user(self):
        """Users read their requests and the ones they follow, but they only
        create and modify their own ones and never delete."""
        vals = {"product_id": self.product.id, "bom_id": self.bom.id}
        requests = self.request_model.create([dict(vals), dict(vals)])
        followed, other = requests
        followed.message_subscribe(self.request_user.partner_id.ids)
        model = self.request_model.with_user(self.request_user)
        own = model.create(dict(vals))
        self.assertEqual(
            model.search([("product_id", "=", self.product.id)]).ids,
            ((own.sudo() + followed).sorted().ids),
        )
        self.assertEqual(followed.with_user(self.request_user).state, "draft")
        own.description = "Test"
        own.button_to_approve()
        self.assertEqual(own.state, "to_approve")
        with self.assertRaises(AccessError):
            other.with_user(self.request_user).read(["state"])
        for request in requests:
            with self.assertRaises(AccessError):
                request.with_user(self.request_user).description = "Test"
        with self.assertRaises(AccessError):
            model.create(dict(vals, requested_by=self.request_manager.id))
        for request in requests + own.sudo():
            with self.assertRaises(AccessError):
                request.with_user(self.request_user).unlink()

    def test_13_access_manager(self):
        """Managers have full access to any request."""
        vals = {"product_id": self.product.id, "bom_id": self.bom.id}
        request = self.request_model.create(vals)
        model = self.request_model.with_user(self.request_manager)
        self.assertIn(request, model.search([]))
        request = request.with_user(self.request_manager)
        request.description = "Test"
        self.assertEqual(request.description, "Test")
        request.unlink()
        self.assertTrue(model.create(dict(vals, requested_by=self.request_user.id)))

    def test_14_access_multi_company(self):
        """Requests of other companies are not accessible, not even to
        managers."""
        company = self.env["res.company"].create({"name": "Other company"})
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        self.env.user.company_ids += company
        request = self.request_model.with_company(company).create(
            {
                "product_id": self.product.id,
                "bom_id": self.bom.id,
                "requested_by": self.request_user.id,
            }
        )
        self.assertEqual(request.picking_type_id, warehouse.manu_type_id)
        for user in (self.request_user, self.request_manager):
            model = self.request_model.with_user(user)
            self.assertNotIn(request, model.search([]))
            for operation in ("read", "write", "create", "unlink"):
                self.assertFalse(model.browse(request.id).has_access(operation))

    def test_15_access_no_group(self):
        """Users without the module groups have no access to requests, but
        the forecast and the replenishment they use consider them."""
        stock_user = new_test_user(self.env, "stock_user", "stock.group_stock_manager")
        request = self.request_model.create(
            {
                "product_id": self.product_orderpoint.id,
                "bom_id": self.product_orderpoint.bom_ids.id,
                "product_qty": 4.0,
                "orderpoint_id": self.orderpoint.id,
                "state": "to_approve",
            }
        )
        for operation in ("read", "write", "create", "unlink"):
            self.assertFalse(request.with_user(stock_user).has_access(operation))
        orderpoint = self.orderpoint.with_user(stock_user)
        self.assertEqual(orderpoint._quantity_in_progress()[orderpoint.id], 4.0)
        docs = (
            self.env["stock.forecasted_product_product"]
            .with_user(stock_user)
            .with_context(warehouse_id=self.warehouse.id)
            .get_report_values(self.product_orderpoint.ids)["docs"]
        )
        quantities = docs["product"][self.product_orderpoint.id]
        self.assertEqual(quantities["mrp_request_qty"], {"in": 4.0, "out": 0.0})
        self.assertEqual(quantities["qty"]["in"], 4.0)

    def test_16_refresh_quantities(self):
        """The server action recomputes the stored quantities."""
        self.procure(self.product)
        request = self._get_request(self.product)
        request.pending_qty = 0.0
        self.env.ref("mrp_request.action_server_mrp_request_refresh").with_user(
            self.request_manager
        ).with_context(active_model="mrp.request", active_ids=request.ids).run()
        self.assertEqual(request.pending_qty, 4.0)

    def test_17_product_form(self):
        """The flag can be set even if no route is selectable on products."""
        self.env["stock.route"].search([]).product_selectable = False
        user = new_test_user(
            self.env,
            "product_manager",
            "stock.group_stock_manager,product.group_product_manager",
        )
        with Form(self.env["product.template"].with_user(user)) as form:
            form.name = "Test product form"
            form.mrp_request = True
        self.assertTrue(form.record.mrp_request)

    def test_18_forecasted_report_template(self):
        """Manual requests, with or without template, are considered in the
        forecasted report of the product template."""
        with Form(self.request_model) as form:
            form.product_id = self.product
            form.product_qty = 4.0
        request = form.save()
        template = self.product.product_tmpl_id
        self.assertEqual(request.product_tmpl_id, template)
        request.button_to_approve()
        self.request_model.create(
            {
                "product_id": self.product.id,
                "product_uom_id": self.product.uom_id.id,
                "bom_id": self.bom.id,
                "product_qty": 3.0,
                "state": "to_approve",
            }
        )
        docs = (
            self.env["stock.forecasted_product_template"]
            .with_context(warehouse_id=self.warehouse.id)
            .get_report_values(template.ids)["docs"]
        )
        self.assertEqual(docs["product"][self.product.id]["mrp_request_qty"]["in"], 7.0)

    def test_19_negative_procurement_manufacture(self):
        """Decreased needs do not generate requests."""
        self.procure(self.product, qty=-4.0)
        self.assertFalse(self._get_request(self.product))

    def test_20_negative_procurement_buy(self):
        """Decreased needs of diverted products neither generate requests nor
        reduce existing purchase lines."""
        product = self.product_route_buy
        vendor = self.env["res.partner"].create({"name": "Test vendor"})
        product.seller_ids = [Command.create({"partner_id": vendor.id, "price": 1.0})]
        self.procure(product, qty=10.0)
        po_line = self.env["purchase.order.line"].search(
            [("product_id", "=", product.id)]
        )
        self.assertEqual(po_line.product_qty, 10.0)
        # Without the flag the standard reduces the line.
        self.procure(product, qty=-1.0)
        self.assertEqual(po_line.product_qty, 9.0)
        product.mrp_request = True
        self.procure(product, qty=-4.0)
        self.assertEqual(po_line.product_qty, 9.0)
        self.assertFalse(self._get_request(product))

    def test_21_pending_qty(self):
        """The pending quantity follows the required one and MOs to close are
        still considered."""
        self.procure(self.product)
        request = self._get_request(self.product)
        request.product_qty = 6.0
        self.assertEqual(request.pending_qty, 6.0)
        workcenter = self.env["mrp.workcenter"].create({"name": "Test workcenter"})
        self.bom.operation_ids = [
            Command.create({"name": "Test", "workcenter_id": workcenter.id})
        ]
        mo = self.production_model.create(
            {
                "product_id": self.product.id,
                "bom_id": self.bom.id,
                "product_qty": 6.0,
                "mrp_request_id": request.id,
            }
        )
        mo.action_confirm()
        self.assertEqual(request.pending_qty, 0.0)
        mo.workorder_ids.button_start()
        mo.workorder_ids.button_finish()
        self.assertEqual(mo.state, "to_close")
        self.assertEqual(request.manufactured_qty, 6.0)
        self.assertEqual(request.pending_qty, 0.0)

    def _create_own_requests(self, count=1):
        vals = {
            "product_id": self.product.id,
            "bom_id": self.bom.id,
            "product_qty": 4.0,
        }
        return self.request_model.with_user(self.request_user).create(
            [dict(vals) for _i in range(count)]
        )

    def test_22_approval_user(self):
        """Users request the approval but they cannot approve in any way."""
        requests = self._create_own_requests(2)
        requests.button_to_approve()
        self.assertEqual(set(requests.mapped("state")), {"to_approve"})
        for records in (requests[0], requests):
            with self.assertRaises(AccessError):
                records.button_approved()
            with self.assertRaises(AccessError):
                records.write({"state": "approved"})
        self.assertEqual(set(requests.mapped("state")), {"to_approve"})
        vals = {"product_id": self.product.id, "bom_id": self.bom.id}
        with self.assertRaises(AccessError):
            requests.create(dict(vals, state="approved"))
        with self.assertRaises(AccessError):
            requests.with_context(default_state="approved").create(vals)
        self.assertEqual(self._get_request(self.product), requests.sudo())

    def test_23_approval_manager(self):
        """Managers approve requests of any user."""
        requests = self._create_own_requests(4).with_user(self.request_manager)
        requests.button_to_approve()
        requests[0].button_approved()
        requests[1].write({"state": "approved"})
        requests[2:].button_approved()
        self.assertEqual(set(requests.mapped("state")), {"approved"})
        request = requests.create(
            {
                "product_id": self.product.id,
                "bom_id": self.bom.id,
                "state": "approved",
            }
        )
        self.assertEqual(request.state, "approved")

    def test_24_approval_button_visibility(self):
        """Only managers see the approve button, in the form and the list."""
        for view_type in ("form", "list"):
            for user, visible in (
                (self.request_user, False),
                (self.request_manager, True),
            ):
                with self.subTest(view_type=view_type, user=user.login):
                    arch = self.request_model.with_user(user).get_view(
                        view_type=view_type
                    )["arch"]
                    self.assertEqual('name="button_approved"' in arch, visible)

    def test_25_approval_automated_flows(self):
        """Procurements launched by users without access to requests still
        create them to be approved, and code running as sudo can approve."""
        self.rule_model = self.rule_model.with_user(self.test_user)
        self.procure(self.product)
        request = self._get_request(self.product)
        self.assertEqual(request.state, "to_approve")
        request.with_user(self.request_user).sudo().button_approved()
        self.assertEqual(request.state, "approved")
