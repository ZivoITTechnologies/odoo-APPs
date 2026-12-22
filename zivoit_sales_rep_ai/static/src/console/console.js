import { Component, onMounted, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;

export class SalesRepConsole extends Component {
    static template = "zivoit_sales_rep_ai.Console";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.log = useRef("log");
        this.input = useRef("input");
        this.context = {};
        this.nextId = 1;
        this.state = useState({
            data: null, lines: [], text: "", phase: "idle", interim: "",
            mute: window.localStorage?.getItem("zsr_mute") === "1",
            canListen: Boolean(Recognition),
        });
        this.suggestions = [
            _t("Brief me"), _t("What new leads came in today?"), _t("Whom did you approach this week?"),
            _t("What is waiting for my approval?"), _t("When can we start a new project?"),
            _t("Which questions couldn't you answer?"),
        ];
        onWillStart(() => this.refresh());
        onMounted(() => this.input.el?.focus());
        onWillUnmount(() => {
            this.closed = true;
            this.recognition?.abort();
            window.speechSynthesis?.cancel();
        });
    }

    async refresh() {
        this.state.data = await this.orm.call("sales.rep.console", "get_state", []);
    }

    get status() {
        const name = this.state.data.agent.name;
        return {
            idle: this.state.canListen ? _t("Tap to talk") : _t("Type your question below"),
            listening: this.state.interim || _t("Listening…"),
            thinking: _t("Checking your records…"),
            speaking: _t("%s is speaking. Tap to stop.", name),
        }[this.state.phase];
    }

    // ---------------------------------------------------------------- voice
    toggleMic() {
        if (this.state.phase === "speaking") {
            window.speechSynthesis.cancel();
            this.state.phase = "idle";
            return;
        }
        if (this.state.phase === "listening") {
            this.recognition.stop();
            return;
        }
        if (this.state.phase !== "idle") {
            return;
        }
        if (!Recognition) {
            this.notification.add(_t("This browser can't listen. Use Chrome or Edge, or type instead."), { type: "warning" });
            return;
        }
        const recognition = new Recognition();
        this.recognition = recognition;
        recognition.lang = this.state.data.agent.language;
        recognition.interimResults = true;
        let heard = "";
        recognition.onresult = (ev) => {
            const parts = [...ev.results];
            heard = parts.filter((r) => r.isFinal).map((r) => r[0].transcript).join(" ");
            this.state.interim = parts.map((r) => r[0].transcript).join(" ");
        };
        recognition.onerror = (ev) => {
            const messages = {
                "not-allowed": _t("The microphone is blocked. Allow it in the browser's address bar."),
                "no-speech": _t("I didn't hear anything."),
                network: _t("Speech recognition needs an internet connection."),
            };
            if (ev.error !== "aborted") {
                this.notification.add(messages[ev.error] || _t("I couldn't listen just now. Please type instead."), { type: "warning" });
            }
        };
        recognition.onend = () => {
            const text = (heard || this.state.interim).trim();
            this.state.interim = "";
            this.state.phase = "idle";
            if (text && !this.closed) {
                this.ask(text);
            }
        };
        this.state.phase = "listening";
        recognition.start();
    }

    speak(text) {
        if (this.state.mute || !window.speechSynthesis) {
            return;
        }
        window.speechSynthesis.cancel();
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = this.state.data.agent.language;
        const voices = window.speechSynthesis.getVoices();
        utterance.voice = voices.find((v) => v.lang.replace("_", "-") === utterance.lang) || null;
        utterance.onend = utterance.onerror = () => {
            if (this.state.phase === "speaking") {
                this.state.phase = "idle";
            }
        };
        this.state.phase = "speaking";
        window.speechSynthesis.speak(utterance);
        // Some browsers have no voice installed and never fire an event.
        setTimeout(() => {
            if (this.state.phase === "speaking" && !window.speechSynthesis.speaking) {
                this.state.phase = "idle";
            }
        }, 1500);
    }

    toggleMute() {
        this.state.mute = !this.state.mute;
        window.localStorage?.setItem("zsr_mute", this.state.mute ? "1" : "0");
        if (this.state.mute) {
            window.speechSynthesis?.cancel();
            if (this.state.phase === "speaking") {
                this.state.phase = "idle";
            }
        }
    }

    // ---------------------------------------------------------------- talking
    onSubmit() {
        const text = this.state.text.trim();
        this.state.text = "";
        this.ask(text);
    }

    async ask(text) {
        if (!text || this.state.phase === "thinking") {
            return;
        }
        window.speechSynthesis?.cancel();
        const line = { id: this.nextId++, who: "me", text };
        this.state.lines.push(line);
        this.state.phase = "thinking";
        this.scroll();
        try {
            const reply = await this.orm.call("sales.rep.console", "ask", [text, this.context]);
            this.context = reply.context || {};
            this.state.lines.find((l) => l.id === line.id).text = reply.heard || text;
            this.state.lines.push({ id: this.nextId++, who: "agent", text: reply.say, cards: reply.cards });
            this.state.phase = "idle";
            this.speak(reply.speak || reply.say);
            await this.refresh();
        } finally {
            if (this.state.phase === "thinking") {
                this.state.phase = "idle";
            }
            this.scroll();
        }
    }

    scroll() {
        // Bring the latest question to the top, so its answer is read from the start.
        setTimeout(() => {
            const asked = [...(this.log.el?.querySelectorAll(".zsr_me") || [])].at(-1);
            if (asked) {
                this.log.el.scrollTo({ top: asked.offsetTop - this.log.el.offsetTop - 8, behavior: "smooth" });
            }
        }, 60);
    }

    // ---------------------------------------------------------------- cards
    toggleCard(card) {
        card.open = !card.open;
    }

    openRecord(card) {
        this.action.doAction({
            type: "ir.actions.act_window", res_model: card.model, res_id: card.id, views: [[false, "form"]], target: "current",
        });
    }

    openSetup(step) {
        this.action.doAction(step.action, { onClose: () => this.refresh() });
    }

    openSettings() {
        this.action.doAction("zivoit_sales_rep_ai.action_agent");
    }

    approve(card) {
        const run = async () => {
            try {
                await this.orm.call("sales.rep.outreach", "action_approve", [[card.id]]);
                const [record] = await this.orm.read("sales.rep.outreach", [card.id], ["state", "failure"]);
                if (record.state === "failed") {
                    this.notification.add(record.failure, { type: "danger", title: _t("Not sent") });
                } else {
                    const done = record.state === "sent" ? _t("Sent.") : _t("Approved. It is now yours to do.");
                    this.notification.add(done, { type: "success" });
                }
                for (const line of this.state.lines) {
                    for (const shown of line.cards || []) {
                        if (shown.type === "outreach" && shown.id === card.id) {
                            shown.state = record.state;
                        }
                    }
                }
            } finally {
                await this.refresh();
            }
        };
        if (card.channel !== "email") {
            return run();
        }
        this.dialog.add(ConfirmationDialog, {
            title: _t("Send this email to %s?", card.title), body: card.body,
            confirmLabel: _t("Send"), confirm: run, cancel: () => {},
        });
    }

    channelIcon(card) {
        return { email: "fa-envelope-o", linkedin: "fa-linkedin", human_call: "fa-phone" }[card.channel];
    }
}

registry.category("actions").add("zivoit_sales_rep_ai.console", SalesRepConsole);
