import { Component, onWillStart, useExternalListener, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { ModelFieldSelector } from "@web/core/model_field_selector/model_field_selector";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

let nextKey = 1;

export const PALETTE = [
    { type: "heading", icon: "fa-header", label: _t("Heading"),
      defaults: { content: "Title {{name}}", heading_level: "h2" } },
    { type: "text", icon: "fa-paragraph", label: _t("Text"),
      defaults: { content: _t("Write your text. Insert values like {{name}}.") } },
    { type: "field", icon: "fa-tag", label: _t("Field"), needsField: true,
      defaults: { label_position: "inline" } },
    { type: "fields_block", icon: "fa-th-list", label: _t("Fields Block"),
      defaults: { block_style: "list", block_columns: 3, lines: [] } },
    { type: "fields_block", icon: "fa-calculator", label: _t("Totals"), key: "totals",
      defaults: { block_style: "totals", col_span: 6, lines: [] } },
    { type: "table", icon: "fa-table", label: _t("Lines Table"), needsField: true,
      defaults: { table_style: "striped", show_header: true, handle_sections: true, total_label: "Total", lines: [] } },
    { type: "address", icon: "fa-address-card-o", label: _t("Address"), needsField: true,
      defaults: { col_span: 6, addr_show_phone: true, addr_show_email: true } },
    { type: "image", icon: "fa-picture-o", label: _t("Image / Logo"), defaults: { image_height: 70, col_span: 4 } },
    { type: "barcode", icon: "fa-barcode", label: _t("Barcode"), needsField: true,
      defaults: { barcode_type: "Code128", image_height: 50, barcode_human: true, col_span: 4 } },
    { type: "barcode", icon: "fa-qrcode", label: _t("QR Code"), key: "qr", needsField: true,
      defaults: { barcode_type: "QR", image_height: 90, barcode_width: 300, col_span: 3 } },
    { type: "signature", icon: "fa-pencil", label: _t("Signature"),
      defaults: { content: _t("Authorised Signatory"), col_span: 4, align: "center", image_height: 60 } },
    { type: "html", icon: "fa-file-text-o", label: _t("Terms / Rich Text"),
      defaults: { content: _t("Terms & Conditions"), content_html: "<p>Payment due within 30 days.</p>" } },
    { type: "separator", icon: "fa-minus", label: _t("Separator"), defaults: {} },
    { type: "spacer", icon: "fa-arrows-v", label: _t("Spacer"), defaults: { image_height: 20 } },
    { type: "page_break", icon: "fa-scissors", label: _t("Page Break"), defaults: {} },
];

const BASE_ELEMENT = {
    col_span: 12, align: "left", font_size: 0, bold: false, italic: false, text_color: false, bg_color: false,
    padding: 0, margin_top: 0, border: false, condition_domain: "[]", content: false, content_html: false,
    heading_level: "h2", field_path: false, label: false, label_position: "inline", block_style: "list",
    block_columns: 3, table_style: "striped", show_header: true, show_row_number: false, handle_sections: true,
    line_domain: "[]", total_label: "Total", image: false, image_height: 60, barcode_type: "Code128",
    barcode_width: 600, barcode_height: 150, barcode_human: true, addr_show_phone: true, addr_show_email: true,
    addr_show_vat: false, lines: [],
};

const TEMPLATE_KEYS = [
    "name", "report_kind", "layout", "orientation", "primary_color", "secondary_color", "text_color",
    "font_family", "base_font_size", "filename_pattern", "excel_mode", "label_layout", "label_width_mm",
    "label_height_mm", "label_cols", "label_gap_mm", "label_copies", "label_show_border",
];

export class ZrsDesigner extends Component {
    static template = "zivoit_report_studio.Designer";
    static components = { ModelFieldSelector };
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.palette = PALETTE;
        this.templateId = this.props.action?.params?.template_id || this.props.action?.context?.active_id;
        this.state = useState({
            loaded: false,
            tpl: {},
            elements: [],
            selectedKey: null,
            mode: "design",
            dirty: false,
            saving: false,
            previewUrl: "",
            samples: [],
            sampleId: false,
            dropIndex: null,
            panel: "element",
        });
        this.history = [];
        this.future = [];
        onWillStart(async () => {
            await this.load();
        });
        useExternalListener(window, "keydown", this.onKeydown.bind(this));
    }

    // ------------------------------------------------------------------
    // Loading & saving
    // ------------------------------------------------------------------
    async load(data) {
        if (!this.templateId) {
            this.state.loaded = true;
            return;
        }
        data = data || (await this.orm.call("zrs.template", "designer_load", [[this.templateId]]));
        this.applyData(data);
        this.state.samples = await this.orm.call("zrs.template", "designer_sample_records", [[this.templateId]]);
        this.state.loaded = true;
    }

    applyData(data) {
        const tpl = {};
        for (const key of [...TEMPLATE_KEYS, "id", "state", "model", "model_label", "is_designer", "selections"]) {
            tpl[key] = data[key];
        }
        this.state.tpl = tpl;
        this.state.elements = (data.elements || []).map((el) => this.normalize(el));
        this.state.sampleId = data.sample_res_id || false;
        this.state.sampleName = data.sample_record_name || "";
        this.state.dirty = false;
        if (!this.state.elements.find((e) => e._key === this.state.selectedKey)) {
            this.state.selectedKey = null;
        }
    }

    normalize(el) {
        const copy = Object.assign({}, BASE_ELEMENT, el);
        copy.type = el.type || el.element_type || "text";
        copy.col_span = parseInt(copy.col_span || 12);
        copy.lines = (el.lines || []).map((line) => Object.assign({ label: "", field_path: "", width: 0,
            align: false, sum_total: false }, line, { _key: nextKey++ }));
        copy._key = nextKey++;
        return copy;
    }

    payload() {
        const data = {};
        for (const key of TEMPLATE_KEYS) {
            data[key] = this.state.tpl[key];
        }
        data.sample_res_id = this.state.sampleId || 0;
        data.elements = this.state.elements.map((el) => {
            const out = {};
            for (const [key, value] of Object.entries(el)) {
                if (!key.startsWith("_") && key !== "id" && key !== "table_model") {
                    out[key] = value;
                }
            }
            out.lines = el.lines.map((line) => ({
                label: line.label || false,
                field_path: line.field_path,
                width: parseInt(line.width || 0),
                align: line.align || false,
                sum_total: !!line.sum_total,
            })).filter((line) => line.field_path);
            return out;
        });
        return data;
    }

    async save(silent = false) {
        if (this.state.saving) {
            return false;
        }
        this.state.saving = true;
        try {
            const result = await this.orm.call("zrs.template", "designer_save", [[this.templateId], this.payload()]);
            const selectedIndex = this.state.elements.findIndex((e) => e._key === this.state.selectedKey);
            this.applyData(result.template);
            if (selectedIndex >= 0 && this.state.elements[selectedIndex]) {
                this.state.selectedKey = this.state.elements[selectedIndex]._key;
            }
            if (!silent) {
                this.notification.add(_t("Template saved"), { type: "success" });
            }
            for (const warning of result.warnings || []) {
                this.notification.add(warning, { type: "warning" });
            }
            return true;
        } finally {
            this.state.saving = false;
        }
    }

    // ------------------------------------------------------------------
    // History
    // ------------------------------------------------------------------
    snapshot() {
        return JSON.stringify({ tpl: TEMPLATE_KEYS.map((k) => this.state.tpl[k]), elements: this.payload().elements });
    }

    pushHistory() {
        this.history.push(this.snapshot());
        if (this.history.length > 60) {
            this.history.shift();
        }
        this.future = [];
        this.state.dirty = true;
    }

    restore(snap) {
        const data = JSON.parse(snap);
        TEMPLATE_KEYS.forEach((key, index) => (this.state.tpl[key] = data.tpl[index]));
        this.state.elements = data.elements.map((el) => this.normalize(el));
        this.state.selectedKey = null;
        this.state.dirty = true;
    }

    undo() {
        if (!this.history.length) {
            return;
        }
        this.future.push(this.snapshot());
        this.restore(this.history.pop());
    }

    redo() {
        if (!this.future.length) {
            return;
        }
        this.history.push(this.snapshot());
        this.restore(this.future.pop());
    }

    markDirty() {
        this.state.dirty = true;
    }

    // ------------------------------------------------------------------
    // Elements
    // ------------------------------------------------------------------
    get selected() {
        return this.state.elements.find((el) => el._key === this.state.selectedKey) || null;
    }

    get isLabel() {
        return this.state.tpl.report_kind === "label";
    }

    paletteItem(item) {
        return item;
    }

    makeElement(item) {
        const el = this.normalize(Object.assign({ type: item.type }, JSON.parse(JSON.stringify(item.defaults))));
        if (item.key === "qr" || item.type === "barcode") {
            el.field_path = "name";
        }
        if (item.type === "address") {
            el.field_path = "partner_id";
        }
        return el;
    }

    addElement(item, index = null) {
        this.pushHistory();
        const el = this.makeElement(item);
        const elements = this.state.elements;
        if (index === null) {
            const selectedIndex = elements.findIndex((e) => e._key === this.state.selectedKey);
            index = selectedIndex >= 0 ? selectedIndex + 1 : elements.length;
        }
        elements.splice(index, 0, el);
        this.state.selectedKey = el._key;
        this.state.panel = "element";
    }

    selectElement(el) {
        this.state.selectedKey = el._key;
        this.state.panel = "element";
    }

    deselect() {
        this.state.selectedKey = null;
        this.state.panel = "page";
    }

    removeElement(el) {
        el = el || this.selected;
        if (!el) {
            return;
        }
        this.pushHistory();
        const index = this.state.elements.findIndex((e) => e._key === el._key);
        this.state.elements.splice(index, 1);
        this.state.selectedKey = null;
    }

    duplicateElement(el) {
        el = el || this.selected;
        if (!el) {
            return;
        }
        this.pushHistory();
        const index = this.state.elements.findIndex((e) => e._key === el._key);
        const copy = this.normalize(JSON.parse(JSON.stringify(Object.assign({}, el, { _key: undefined }))));
        this.state.elements.splice(index + 1, 0, copy);
        this.state.selectedKey = copy._key;
    }

    moveElement(el, delta) {
        const elements = this.state.elements;
        const index = elements.findIndex((e) => e._key === el._key);
        const target = index + delta;
        if (target < 0 || target >= elements.length) {
            return;
        }
        this.pushHistory();
        const [item] = elements.splice(index, 1);
        elements.splice(target, 0, item);
    }

    // drag & drop -------------------------------------------------------
    onPaletteDragStart(ev, index) {
        ev.dataTransfer.setData("text/plain", "zrs-new:" + index);
        ev.dataTransfer.effectAllowed = "copy";
    }

    onCardDragStart(ev, el) {
        ev.dataTransfer.setData("text/plain", "zrs-move:" + el._key);
        ev.dataTransfer.effectAllowed = "move";
    }

    onCardDragOver(ev, index) {
        ev.preventDefault();
        const rect = ev.currentTarget.getBoundingClientRect();
        const after = ev.clientX > rect.left + rect.width / 2 || ev.clientY > rect.top + rect.height * 0.75;
        this.state.dropIndex = after ? index + 1 : index;
    }

    onCanvasDragOver(ev) {
        ev.preventDefault();
        if (ev.target === ev.currentTarget) {
            this.state.dropIndex = this.state.elements.length;
        }
    }

    onDragLeaveCanvas(ev) {
        if (!ev.currentTarget.contains(ev.relatedTarget)) {
            this.state.dropIndex = null;
        }
    }

    onDrop(ev) {
        ev.preventDefault();
        const data = ev.dataTransfer.getData("text/plain") || "";
        let index = this.state.dropIndex;
        this.state.dropIndex = null;
        if (index === null || index === undefined) {
            index = this.state.elements.length;
        }
        if (data.startsWith("zrs-new:")) {
            const item = this.palette[parseInt(data.split(":")[1])];
            if (item) {
                this.addElement(item, index);
            }
        } else if (data.startsWith("zrs-move:")) {
            const key = parseInt(data.split(":")[1]);
            const elements = this.state.elements;
            const from = elements.findIndex((e) => e._key === key);
            if (from < 0) {
                return;
            }
            this.pushHistory();
            const [item] = elements.splice(from, 1);
            elements.splice(from < index ? index - 1 : index, 0, item);
            this.state.selectedKey = item._key;
        }
    }

    // properties -------------------------------------------------------
    setProp(el, name, value) {
        this.pushHistory();
        el[name] = value;
    }

    onInput(el, name, ev) {
        if (!this._typing) {
            this.pushHistory();
            this._typing = true;
            clearTimeout(this._typingTimer);
        }
        clearTimeout(this._typingTimer);
        this._typingTimer = setTimeout(() => (this._typing = false), 800);
        const target = ev.target;
        let value = target.type === "checkbox" ? target.checked : target.value;
        if (target.type === "number") {
            value = parseFloat(value || 0);
        }
        el[name] = value;
        this.state.dirty = true;
    }

    onTplInput(name, ev) {
        this.onInput(this.state.tpl, name, ev);
    }

    onColSpan(el, ev) {
        this.setProp(el, "col_span", parseInt(ev.target.value));
    }

    async onPathChange(el, path, fieldInfo) {
        this.pushHistory();
        el.field_path = path || false;
        if (el.type === "table") {
            el.table_model = fieldInfo?.fieldDef?.relation || false;
            if (!el.table_model && path) {
                const info = await this.orm.call("zrs.template", "designer_field_info",
                    [[this.templateId], this.state.tpl.model, path]);
                el.table_model = info.relation;
            }
            el.lines = [];
        }
    }

    onLinePathChange(line, path, fieldInfo) {
        this.pushHistory();
        line.field_path = path;
        if (!line.label && fieldInfo?.fieldDef?.string) {
            line.label = fieldInfo.fieldDef.string;
        }
    }

    lineModel(el) {
        return el.type === "table" ? el.table_model : this.state.tpl.model;
    }

    addLine(el) {
        this.pushHistory();
        el.lines.push({ label: "", field_path: "", width: 0, align: false, sum_total: false, _key: nextKey++ });
    }

    removeLine(el, line) {
        this.pushHistory();
        el.lines.splice(el.lines.indexOf(line), 1);
    }

    moveLine(el, line, delta) {
        const index = el.lines.indexOf(line);
        const target = index + delta;
        if (target < 0 || target >= el.lines.length) {
            return;
        }
        this.pushHistory();
        el.lines.splice(index, 1);
        el.lines.splice(target, 0, line);
    }

    fieldFilter(el) {
        return (fieldDef) => {
            if (["json", "properties", "properties_definition", "separator"].includes(fieldDef.type)) {
                return false;
            }
            if (el && el.type === "table") {
                return ["one2many", "many2many"].includes(fieldDef.type);
            }
            if (el && (el.type === "image" || (el.type === "signature"))) {
                return ["many2one", "binary", "image"].includes(fieldDef.type) || fieldDef.type === "many2one";
            }
            if (el && el.type === "address") {
                return fieldDef.type === "many2one";
            }
            return true;
        };
    }

    lineFilter() {
        return (fieldDef) => !["json", "properties", "properties_definition", "separator", "one2many"]
            .includes(fieldDef.type);
    }

    async onImageUpload(el, ev) {
        const file = ev.target.files[0];
        if (!file) {
            return;
        }
        const data = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(",")[1]);
            reader.readAsDataURL(file);
        });
        this.pushHistory();
        el.image = data;
        el.field_path = false;
    }

    insertPlaceholder(el, path) {
        if (!path) {
            return;
        }
        this.pushHistory();
        el.content = `${el.content || ""}{{${path}}}`;
    }

    // ------------------------------------------------------------------
    // Rendering helpers for the canvas
    // ------------------------------------------------------------------
    paletteFor(el) {
        if (el.type === "barcode" && el.barcode_type === "QR") {
            return this.palette.find((p) => p.key === "qr");
        }
        if (el.type === "fields_block" && el.block_style === "totals") {
            return this.palette.find((p) => p.key === "totals");
        }
        return this.palette.find((p) => p.type === el.type && !p.key) || this.palette[0];
    }

    tokens(text) {
        const parts = [];
        const regex = /\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}/g;
        let last = 0;
        let match;
        const source = text || "";
        while ((match = regex.exec(source))) {
            if (match.index > last) {
                parts.push({ text: source.slice(last, match.index) });
            }
            parts.push({ field: match[1] });
            last = regex.lastIndex;
        }
        if (last < source.length) {
            parts.push({ text: source.slice(last) });
        }
        return parts;
    }

    stripHtml(html) {
        // DOMParser documents are inert: no script runs and no image loads.
        const doc = new DOMParser().parseFromString(html || "", "text/html");
        return (doc.body.textContent || "").slice(0, 160);
    }

    cardStyle(el) {
        const styles = [`grid-column: span ${el.col_span || 12}`];
        if (el.align) {
            styles.push(`text-align: ${el.align}`);
        }
        if (el.bg_color) {
            styles.push(`background-color: ${el.bg_color}`);
        }
        if (el.text_color) {
            styles.push(`color: ${el.text_color}`);
        }
        if (el.bold) {
            styles.push("font-weight: bold");
        }
        if (el.italic) {
            styles.push("font-style: italic");
        }
        if (el.font_size) {
            styles.push(`font-size: ${el.font_size}px`);
        }
        if (el.margin_top) {
            styles.push(`margin-top: ${el.margin_top}px`);
        }
        return styles.join("; ");
    }

    get paperStyle() {
        const tpl = this.state.tpl;
        const styles = [`--zrs-primary: ${tpl.primary_color || "#1F3B73"}`,
            `--zrs-secondary: ${tpl.secondary_color || "#EAF0FA"}`, `color: ${tpl.text_color || "#222"}`];
        if (this.isLabel) {
            const ratio = (tpl.label_height_mm || 38) / (tpl.label_width_mm || 63);
            styles.push(`width: 460px; min-height: ${Math.round(460 * ratio)}px`);
        } else if (tpl.orientation === "landscape") {
            styles.push("width: 1000px; min-height: 700px");
        }
        return styles.join("; ");
    }

    hasCondition(el) {
        return el.condition_domain && !["[]", "", "()"].includes(el.condition_domain.trim());
    }

    selectionOf(name) {
        return (this.state.tpl.selections || {})[name] || [];
    }

    // ------------------------------------------------------------------
    // Toolbar
    // ------------------------------------------------------------------
    async ensureSaved() {
        if (this.state.dirty) {
            return await this.save(true);
        }
        return true;
    }

    async togglePreview() {
        if (this.state.mode === "preview") {
            this.state.mode = "design";
            return;
        }
        await this.ensureSaved();
        this.refreshPreview();
        this.state.mode = "preview";
    }

    refreshPreview() {
        const resId = this.state.sampleId || "";
        this.state.previewUrl = `/zivoit_report_studio/preview/${this.templateId}?res_id=${resId}&t=${Date.now()}`;
    }

    async onSampleChange(ev) {
        this.state.sampleId = parseInt(ev.target.value) || false;
        this.state.dirty = true;
        await this.save(true);
        if (this.state.mode === "preview") {
            this.refreshPreview();
        }
    }

    async publish() {
        await this.ensureSaved();
        await this.orm.call("zrs.template", "action_publish", [[this.templateId]]);
        this.notification.add(_t("Published: the report is now in the Print menu."), { type: "success" });
        await this.load();
    }

    async unpublish() {
        await this.orm.call("zrs.template", "action_unpublish", [[this.templateId]]);
        await this.load();
    }

    async printPdf() {
        await this.ensureSaved();
        const action = await this.orm.call("zrs.template", "action_print_sample", [[this.templateId]]);
        await this.action.doAction(action);
    }

    async downloadExcel() {
        await this.ensureSaved();
        const action = await this.orm.call("zrs.template", "action_download_xlsx", [[this.templateId]]);
        await this.action.doAction(action);
    }

    async saveVersion() {
        await this.ensureSaved();
        await this.orm.call("zrs.template", "action_save_version", [[this.templateId]]);
        this.notification.add(_t("Version saved"), { type: "info" });
    }

    async openAi() {
        await this.ensureSaved();
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "zrs.ai.wizard",
            views: [[false, "form"]],
            target: "new",
            context: { default_template_id: this.templateId },
        });
    }

    async openForm() {
        await this.ensureSaved();
        await this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "zrs.template",
            res_id: this.templateId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    onKeydown(ev) {
        const tag = (ev.target.tagName || "").toLowerCase();
        const editing = ["input", "textarea", "select"].includes(tag) || ev.target.isContentEditable;
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
            ev.preventDefault();
            this.save();
        } else if (!editing && (ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") {
            ev.preventDefault();
            ev.shiftKey ? this.redo() : this.undo();
        } else if (!editing && (ev.key === "Delete") && this.selected) {
            this.removeElement();
        }
    }
}

registry.category("actions").add("zrs_designer", ZrsDesigner);
