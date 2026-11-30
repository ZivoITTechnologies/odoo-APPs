import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("zrs_designer_tour", {
    steps: () => [
        {
            content: "Designer is loaded",
            trigger: ".o_zrs_designer .o_zrs_palette",
        },
        {
            content: "Add a heading block",
            trigger: ".o_zrs_palette_item[data-type='heading']",
            run: "click",
        },
        {
            content: "Heading card is selected",
            trigger: ".o_zrs_card.o_zrs_selected[data-type='heading']",
        },
        {
            content: "Edit the heading text",
            trigger: ".o_zrs_props textarea.o_zrs_content",
            run: "edit Tour Heading {{name}}",
        },
        {
            content: "Placeholder chip is shown on the canvas",
            trigger: ".o_zrs_card.o_zrs_selected .o_zrs_chip:contains(name)",
        },
        {
            content: "Make it half width",
            trigger: ".o_zrs_props select.o_zrs_colspan",
            run: "select 6",
        },
        {
            content: "Add a separator",
            trigger: ".o_zrs_palette_item[data-type='separator']",
            run: "click",
        },
        {
            content: "Remove the separator",
            trigger: ".o_zrs_card.o_zrs_selected[data-type='separator'] .o_zrs_remove",
            run: "click",
        },
        {
            content: "Separator removed",
            trigger: ".o_zrs_designer:not(:has(.o_zrs_card[data-type='separator']))",
        },
        {
            content: "Open page settings",
            trigger: ".o_zrs_props .o_zrs_tab_page",
            run: "click",
        },
        {
            content: "Switch to clean layout",
            trigger: ".o_zrs_props select.o_zrs_layout",
            run: "select clean",
        },
        {
            content: "Save",
            trigger: ".o_zrs_toolbar .o_zrs_save",
            run: "click",
        },
        {
            content: "Saved (no unsaved badge)",
            trigger: ".o_zrs_toolbar:not(:has(.o_zrs_dirty))",
        },
        {
            content: "Open the live preview",
            trigger: ".o_zrs_toolbar .o_zrs_preview_btn",
            run: "click",
        },
        {
            content: "Preview iframe is displayed",
            trigger: ".o_zrs_stage iframe.o_zrs_preview_frame",
        },
        {
            content: "Back to design mode",
            trigger: ".o_zrs_toolbar .o_zrs_preview_btn",
            run: "click",
        },
        {
            content: "Publish",
            trigger: ".o_zrs_toolbar .o_zrs_publish",
            run: "click",
        },
        {
            content: "Published badge",
            trigger: ".o_zrs_toolbar .badge.text-bg-success",
        },
    ],
});
