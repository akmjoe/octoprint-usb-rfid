/*
 * OctoPrint USB RFID - frontend
 *
 * Shows reader status in the settings, pops up notifications when a tag is
 * scanned, and offers a dialog to link unknown tags / choose the tool.
 */
$(function () {
    var PLUGIN = "usb_rfid";

    function UsbRfidViewModel(parameters) {
        var self = this;

        self.settingsViewModel = parameters[0];
        self.loginState = parameters[1];
        self.access = parameters[2];

        self.s = undefined; // plugin settings, set in onBeforeBinding

        // --- state from the backend ---
        self.loaded = ko.observable(false);
        self.status = ko.observable({state: "unknown", detail: ""});
        self.lastScan = ko.observable(null);
        self.ports = ko.observableArray([]);
        self.printerPorts = ko.observableArray([]);
        self.spoolmanPlugin = ko.observable(true);
        self.pyscard = ko.observable(true);

        self.statusText = ko.pureComputed(function () {
            return {
                connected: "Connected",
                waiting: "Waiting for reader",
                starting: "Starting",
                error: "Error",
                disabled: "Disabled",
                stopped: "Stopped"
            }[self.status().state] || "Unknown";
        });
        self.statusCss = ko.pureComputed(function () {
            return {
                connected: "label-success",
                waiting: "label-warning",
                error: "label-important"
            }[self.status().state] || "";
        });

        self.extruderCount = function () {
            var profile = self.settingsViewModel.printerProfiles.currentProfileData();
            return profile ? profile.extruder.count() : 1;
        };

        self.toolOptions = ko.pureComputed(function () {
            var count = self.extruderCount();
            var options = [];
            if (count > 1) {
                options.push({value: -1, label: "Ask each time"});
            }
            for (var i = 0; i < Math.max(count, 1); i++) {
                options.push({value: i, label: "Tool " + i});
            }
            return options;
        });

        self.portOptions = ko.pureComputed(function () {
            var printer = self.printerPorts();
            var options = _.map(self.ports(), function (port) {
                var isPrinter = printer.indexOf(port.target) !== -1;
                var label = port.path;
                if (port.target !== port.path) label += "  → " + port.target;
                if (isPrinter) label += "  (printer - do not use)";
                return {path: port.path, label: label, target: port.target};
            });
            // Keep the saved device selectable while it is unplugged, so opening
            // the settings doesn't silently clear it.
            var current = self.s ? self.s.pn532_device() : "";
            if (current && !_.find(options, {path: current})) {
                options.unshift({path: current, label: current + "  (not connected)"});
            }
            return options;
        });

        // --- feedback G-code ---
        self.feedbackSettings = [
            {key: "gcode_spool_set", label: "Spool set", placeholder: "M300 S1500 P150"},
            {key: "gcode_unknown_tag", label: "Unknown tag", placeholder: "M300 S400 P300"},
            {key: "gcode_error", label: "Error", placeholder: "M300 S300 P120\nG4 P80\nM300 S300 P120"}
        ];

        // Same filtering as feedback_gcode_lines() in the backend
        self.gcodeLines = function (script) {
            return _.filter(_.map((script || "").split("\n"), function (line) {
                return line.trim();
            }), function (line) {
                return line && line.charAt(0) !== ";";
            });
        };

        // Sends what's in the box now, so it can be tried before saving
        self.testGcode = function (item) {
            var lines = self.gcodeLines(self.s[item.key]());
            if (!lines.length) {
                self.notify("USB RFID", "Enter some G-code first.", "notice");
                return;
            }
            OctoPrint.control.sendGcode(lines).fail(function (xhr) {
                self.notify("USB RFID", xhr.status === 409
                    ? "Connect the printer first."
                    : "Could not send the G-code.", "error");
            });
        };

        // --- dialog ---
        self.dialog = undefined;
        self.dialogMode = ko.observable("");
        self.dialogUid = ko.observable("");
        self.dialogLabel = ko.observable("");
        self.dialogSpoolId = ko.observable(null);
        self.dialogError = ko.observable("");
        self.canLink = ko.observable(true);
        self.spools = ko.observableArray([]);
        self.spoolsLoading = ko.observable(false);
        self.selectedSpool = ko.observable();
        self.busy = ko.observable(false);
        self.toolList = ko.observableArray([]);

        self.canControl = function () {
            return self.loginState.hasPermission(self.access.permissions.CONTROL);
        };

        // --- backend calls ---
        self.fetchState = function () {
            if (!self.loginState.hasPermission(self.access.permissions.STATUS)) return;
            OctoPrint.simpleApiGet(PLUGIN).done(function (data) {
                self.status(data.status);
                self.lastScan(data.last_scan);
                self.ports(data.ports);
                self.printerPorts(data.printer_ports);
                self.spoolmanPlugin(data.spoolman_plugin);
                self.pyscard(data.pyscard);
                self.loaded(true);
            });
        };

        self.restartReader = function () {
            OctoPrint.simpleApiCommand(PLUGIN, "restart", {});
        };

        self.loadSpools = function () {
            self.spools([]);
            self.spoolsLoading(true);
            OctoPrint.simpleApiGet(PLUGIN, {data: {spools: 1}})
                .done(function (data) {
                    self.spools(data.spools);
                })
                .fail(function (xhr) {
                    self.dialogError(self.errorText(xhr));
                })
                .always(function () {
                    self.spoolsLoading(false);
                });
        };

        self.errorText = function (xhr) {
            return (xhr.responseJSON && xhr.responseJSON.error) || "Request failed";
        };

        self.sendCommand = function (command, payload) {
            self.busy(true);
            self.dialogError("");
            // On success the backend sends a spool_set message (which closes the
            // dialog) or a choose_tool message (which switches it to tool mode).
            OctoPrint.simpleApiCommand(PLUGIN, command, payload)
                .fail(function (xhr) {
                    self.dialogError(self.errorText(xhr));
                })
                .always(function () {
                    self.busy(false);
                });
        };

        self.linkSpool = function () {
            self.sendCommand("link", {uid: self.dialogUid(), spool_id: self.selectedSpool()});
        };

        self.chooseTool = function (tool) {
            self.sendCommand("activate", {spool_id: self.dialogSpoolId(), tool: tool});
        };

        self.openDialog = function (mode) {
            self.dialogMode(mode);
            self.dialogError("");
            self.busy(false);
            if (!self.dialog.is(":visible")) {
                self.dialog.modal("show");
            }
        };

        // --- refreshing OctoPrint-Spoolman's sidebar ---
        self.pendingSpoolmanRefresh = false;

        self.refreshSpoolman = function () {
            if (self.settingsViewModel.isDialogActive()) {
                // Reloading settings now would throw away unsaved edits
                self.pendingSpoolmanRefresh = true;
                return;
            }
            $.when(self.settingsViewModel.requestData()).always(function () {
                var api = window.pluginSpoolmanApi;
                if (api && api.getSpoolmanSpools && api.getSpoolmanSpools.invalidate) {
                    api.getSpoolmanSpools.invalidate();
                }
            });
        };

        self.notify = function (title, text, type) {
            new PNotify({title: title, text: text, type: type, hide: type !== "error"});
        };

        // --- OctoPrint callbacks ---
        self.onBeforeBinding = function () {
            self.s = self.settingsViewModel.settings.plugins.usb_rfid;
        };

        self.onStartup = function () {
            self.dialog = $("#usb_rfid_dialog");
        };

        self.onUserLoggedIn = self.fetchState;
        self.onSettingsShown = self.fetchState;

        self.onSettingsHidden = function () {
            if (self.pendingSpoolmanRefresh) {
                self.pendingSpoolmanRefresh = false;
                self.refreshSpoolman();
            }
        };

        self.onDataUpdaterPluginMessage = function (plugin, data) {
            if (plugin !== PLUGIN) return;

            switch (data.type) {
                case "status":
                    self.status({state: data.state, detail: data.detail});
                    break;

                case "scan":
                    self.lastScan(data);
                    break;

                case "spool_set":
                    self.refreshSpoolman();
                    if (self.dialog && self.dialog.is(":visible")) self.dialog.modal("hide");
                    self.notify("Spool selected", "Tool " + data.tool + ": " + _.escape(data.label), "success");
                    break;

                case "unknown_tag":
                    if (self.canControl() && document.visibilityState === "visible") {
                        self.dialogUid(data.uid);
                        self.canLink(data.can_link);
                        self.selectedSpool(undefined);
                        self.openDialog("link");
                        if (data.can_link) self.loadSpools();
                    } else {
                        self.notify("Unknown tag", "Tag " + _.escape(data.uid) + " is not linked to a spool.", "notice");
                    }
                    break;

                case "choose_tool":
                    if (!self.canControl()) break;
                    self.dialogSpoolId(data.spool_id);
                    self.dialogLabel(data.label);
                    self.toolList(_.range(data.tools));
                    self.openDialog("tool");
                    break;

                case "error":
                    self.notify("USB RFID", _.escape(data.message), "error");
                    break;
            }
        };
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: UsbRfidViewModel,
        dependencies: ["settingsViewModel", "loginStateViewModel", "accessViewModel"],
        elements: ["#settings_plugin_usb_rfid", "#usb_rfid_dialog"]
    });
});
