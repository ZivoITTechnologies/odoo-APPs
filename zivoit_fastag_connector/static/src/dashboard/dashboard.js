/** @odoo-module **/
import { Component, onWillStart, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { cookie } from "@web/core/browser/cookie";
import { formatCurrency } from "@web/core/currency";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const MODULE = "zivoit_fastag_connector";

export class FastagDashboard extends Component {
    static template = `${MODULE}.Dashboard`;
    static components = { Layout };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.trendRef = useRef("trend");
        this.vehicleRef = useRef("vehicles");
        this.periods = [
            { days: 30, label: _t("30 days") },
            { days: 90, label: _t("90 days") },
            { days: 365, label: _t("12 months") },
        ];
        this.state = useState({ days: 30, data: null });
        this.charts = [];
        onWillStart(async () => {
            await Promise.all([loadBundle("web.chartjs_lib"), this.load(30)]);
        });
        useEffect(
            () => this.renderCharts(),
            () => [this.state.data]
        );
        onWillUnmount(() => this.destroyCharts());
    }

    async load(days) {
        const data = await this.orm.call("zivoit.fastag.transaction", "get_dashboard_data", [days]);
        this.state.days = days;
        this.state.data = data;
    }

    money(value, short = false) {
        return formatCurrency(value, this.state.data.currency_id, short ? { digits: [16, 0] } : {});
    }

    destroyCharts() {
        this.charts.forEach((chart) => chart.destroy());
        this.charts = [];
    }

    renderCharts() {
        this.destroyCharts();
        const dark = cookie.get("color_scheme") === "dark";
        const ink = dark ? "#d5dbe6" : "#3d4a63";
        const grid = dark ? "rgba(255,255,255,0.12)" : "rgba(14,27,61,0.10)";
        const fill = dark ? "#4aa3d8" : "#1b7fb5";
        const { trend, vehicles } = this.state.data;
        const options = (horizontal) => {
            const value = {
                beginAtZero: true,
                grid: { color: grid },
                border: { display: false },
                ticks: { color: ink, maxTicksLimit: 6, callback: (amount) => this.money(amount, true) },
            };
            const label = {
                grid: { display: false },
                ticks: { color: ink, maxRotation: 0, autoSkip: !horizontal, autoSkipPadding: 12 },
            };
            return {
                indexAxis: horizontal ? "y" : "x",
                maintainAspectRatio: false,
                animation: false,
                scales: horizontal ? { x: value, y: label } : { x: label, y: value },
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        displayColors: false,
                        callbacks: { label: (item) => this.money(item.raw) },
                    },
                },
            };
        };
        const bars = (labels, data) => ({
            labels,
            datasets: [{ data, backgroundColor: fill, borderRadius: 4, maxBarThickness: 26 }],
        });
        if (this.trendRef.el) {
            this.charts.push(
                new Chart(this.trendRef.el, {
                    type: "bar",
                    data: bars(trend.labels, trend.values),
                    options: options(false),
                })
            );
        }
        if (this.vehicleRef.el) {
            const config = options(true);
            config.onClick = (_event, elements) => {
                if (elements.length) {
                    this.openCosts([["vehicle_id", "=", vehicles[elements[0].index].id]]);
                }
            };
            this.charts.push(
                new Chart(this.vehicleRef.el, {
                    type: "bar",
                    data: bars(
                        vehicles.map((vehicle) => vehicle.name),
                        vehicles.map((vehicle) => vehicle.amount)
                    ),
                    options: config,
                })
            );
        }
    }

    openCosts(domain = []) {
        const { date_from, date_to } = this.state.data;
        return this.open("action_fastag_transaction", [
            ["type", "!=", "recharge"],
            ["date_day", ">=", date_from],
            ["date_day", "<=", date_to],
            ...domain,
        ]);
    }

    openRefunds() {
        return this.openCosts([["type", "=", "refund"]]);
    }

    openPlaza(id) {
        return this.openCosts([["plaza_id", "=", id]]);
    }

    openReview(alertId) {
        const domain = [["review_state", "=", "to_review"]];
        if (alertId) {
            domain.push(["alert_ids", "in", [alertId]]);
        }
        return this.open("action_fastag_review", domain);
    }

    openAccounts() {
        return this.action.doAction(`${MODULE}.action_fastag_account`);
    }

    openAccount(id) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "zivoit.fastag.account",
            res_id: id,
            views: [[false, "form"]],
        });
    }

    async open(xmlid, domain) {
        const action = await this.action.loadAction(`${MODULE}.${xmlid}`);
        return this.action.doAction({ ...action, domain, context: {} });
    }

    importStatement() {
        return this.action.doAction(`${MODULE}.action_fastag_import`, {
            onClose: () => this.load(this.state.days),
        });
    }
}

registry.category("actions").add("zivoit_fastag_dashboard", FastagDashboard);
