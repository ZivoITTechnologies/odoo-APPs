/** @odoo-module **/
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("zivoit_meta_dashboard_tour", {
    steps: () => [
        {
            content: "Dashboard header is rendered",
            trigger: ".o_zivo_meta_dashboard .o_zmd_title",
        },
        {
            content: "KPI tiles are rendered",
            trigger: ".o_zmd_kpi_primary .o_zmd_kpi_value",
        },
        {
            content: "Switch to 7 days",
            trigger: ".o_zmd_period button:contains('7 days')",
            run: "click",
        },
        {
            content: "Daily bars reloaded for 7 days",
            trigger: ".o_zmd_bars:has(.o_zmd_bar_col:nth-child(7)):not(:has(.o_zmd_bar_col:nth-child(8)))",
        },
    ],
});
