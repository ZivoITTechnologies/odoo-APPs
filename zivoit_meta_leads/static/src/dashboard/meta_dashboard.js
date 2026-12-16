/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class ZivoitMetaDashboard extends Component {
    static template = "zivoit_meta_leads.MetaDashboard";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ days: 30, data: null, loading: true });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        this.state.data = await this.orm.call("zivoit.meta.account", "get_dashboard_data", [this.state.days]);
        this.state.loading = false;
    }

    async setDays(days) {
        this.state.days = days;
        await this.load();
    }

    barHeight(count) {
        const max = this.state.data.max_day || 1;
        return Math.max(Math.round((count / max) * 100), count ? 4 : 0);
    }

    share(count, list) {
        const total = list.reduce((s, r) => s + r.count, 0) || 1;
        return Math.round((count * 100) / total);
    }

    formatDuration(seconds) {
        if (!seconds) {
            return "-";
        }
        if (seconds < 60) {
            return `${seconds}s`;
        }
        if (seconds < 3600) {
            return `${Math.round(seconds / 60)} min`;
        }
        return `${(seconds / 3600).toFixed(1)} h`;
    }

    formatMoney(value) {
        const cur = this.state.data.kpi.currency || "";
        return `${cur} ${Math.round(value || 0).toLocaleString()}`;
    }

    stateLabel(state) {
        return {
            pending: "Queued", done: "Created", merged: "Merged", duplicate: "Duplicate",
            skipped: "Ignored", failed: "Failed",
        }[state] || state;
    }

    openLogs(domain, name) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: name || "Lead Events",
            res_model: "zivoit.meta.lead.log",
            views: [[false, "list"], [false, "form"]],
            domain: domain || [],
        });
    }

    openCrm(domain) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "Meta Leads",
            res_model: "crm.lead",
            views: [[false, "list"], [false, "kanban"], [false, "form"]],
            domain: [["meta_leadgen_id", "!=", false], ...(domain || [])],
        });
    }

    openRecord(model, id) {
        this.action.doAction({ type: "ir.actions.act_window", res_model: model, res_id: id, views: [[false, "form"]] });
    }

    openAction(xmlid) {
        this.action.doAction(xmlid);
    }
}

registry.category("actions").add("zivoit_meta_leads.dashboard", ZivoitMetaDashboard);
