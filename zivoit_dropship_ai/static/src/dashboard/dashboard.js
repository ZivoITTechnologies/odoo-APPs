/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class ZivoDsDashboard extends Component {
    static template = "zivoit_dropship_ai.Dashboard";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ data: null, loading: true });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        this.state.data = await this.orm.call("zivo.ds.dashboard", "get_dashboard_data", []);
        this.state.loading = false;
    }

    open(resModel, domain, name) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name,
            res_model: resModel,
            domain,
            views: [[false, "list"], [false, "form"]],
            target: "current",
        });
    }

    openException(type, label) {
        this.open("zivo.ds.exception", [["exception_type", "=", type], ["state", "in", ["new", "in_progress"]]], label);
    }

    openRecord(resModel, id) {
        this.action.doAction({ type: "ir.actions.act_window", res_model: resModel, res_id: id, views: [[false, "form"]] });
    }

    openCopilot() {
        this.action.doAction("zivoit_dropship_ai.action_zivo_ds_copilot");
    }

    scoreClass(score) {
        if (score >= 85) return "o_zivo_good";
        if (score >= 70) return "o_zivo_ok";
        if (score >= 50) return "o_zivo_warn";
        return "o_zivo_bad";
    }
}

registry.category("actions").add("zivo_ds_dashboard", ZivoDsDashboard);
