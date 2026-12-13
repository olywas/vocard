const CONNECTION_REPLACED = 4001;

class Socket {
    constructor(player, url) {
        this.player = player;
        this.url = url;
        this.socket = null;
        this.heartbeatInterval = null;
        this.heartbeatMessage = { op: "heartbeat" };
        this.DISCONNECT_DELAY = 30000; // Delay before disconnecting (in milliseconds)
        this.RECONNECT_BASE_DELAY = 2000; // Initial delay for reconnect attempts (2 seconds)
        this.RECONNECT_MAX_DELAY = 30000; // Maximum delay for reconnect attempts (30 seconds)
        this.reconnectAttempts = 0; // Track the number of reconnect attempts
        this.disconnectTimeout = null;
        this.waitingForActivation = false;

        // Binding methods
        this.handleVisibilityChange = this.handleVisibilityChange.bind(this);
        this.resumeReplacedConnection = this.resumeReplacedConnection.bind(this);

        this.initVisibilityListener();
    }

    // Initialize the socket connection
    connect() {
        this.waitingForActivation = false;
        this.socket = new WebSocket(this.url);

        this.socket.onopen = () => {
            console.log("Connected to server!");
            updateWarningBar(false); // Custom function to update UI (assumed to exist)
            this.startHeartbeat();
            if (this.callback) this.addMessageListener(this.callback);
            this.reconnectAttempts = 0; // Reset reconnect attempts on successful connection
        };

        const current = this.socket;
        current.onclose = async (event) => {
            if (current !== this.socket) return;
            console.log("Disconnected from server!");
            updateWarningBar(true); // Custom function to update UI (assumed to exist)
            this.player.updateSelectedBot(null);
            this.player.init();
            this.stopHeartbeat();
            if (event.code === CONNECTION_REPLACED) {
                this.waitingForActivation = true;
                return;
            }
            if (event.code === 1008 && event.reason === "Dashboard session expired") {
                window.location.replace("/");
                return;
            }
            // The browser hides the HTTP status when a new handshake fails.
            if (event.code === 1006 && document.visibilityState === "visible") {
                try {
                    const response = await fetch("/", {
                        method: "HEAD", redirect: "manual", cache: "no-store",
                        signal: AbortSignal.timeout(6000)
                    });
                    if (current !== this.socket) return;
                    if (response.type === "opaqueredirect") {
                        window.location.replace("/");
                        return;
                    }
                } catch (_) {
                    // The proxy or network may be down. Retry with backoff.
                }
            }
            if (current === this.socket) this.scheduleReconnect();
        };

        this.socket.onerror = (error) => {
            console.error("WebSocket error: ", error); // onclose schedules one retry.
        };
    }

    // Schedule a reconnect with a delay (exponential backoff with a cap)
    scheduleReconnect() {
        if (document.visibilityState === "visible") {
            const delay = Math.min(
                this.RECONNECT_BASE_DELAY * Math.pow(2, this.reconnectAttempts),
                this.RECONNECT_MAX_DELAY
            );
            this.reconnectAttempts += 1;
            console.log(`Reconnecting in ${delay}ms...`);
            setTimeout(() => this.reconnect(), delay);
        }
    }

    // Attempt to reconnect if the socket is closed
    reconnect() {
        if (!this.waitingForActivation && (!this.socket || this.socket.readyState === WebSocket.CLOSED)) {
            console.log("Attempting to reconnect...");
            this.connect();
        }
    }

    resumeReplacedConnection() {
        if (this.waitingForActivation && document.visibilityState === "visible") {
            this.waitingForActivation = false;
            this.reconnect();
        }
    }

    // Disconnect the socket
    disconnect() {
        if (this.socket) {
            console.log("Disconnecting WebSocket...");
            this.stopHeartbeat();
            const current = this.socket;
            this.socket = null;
            this.player.updateSelectedBot(null);
            this.player.init();
            current.close();
        }
    }

    // Send a message via WebSocket
    send(msg) {
        if (this.socket && this.socket.readyState === WebSocket.OPEN) {
            this.socket.send(JSON.stringify(msg));
        }
    }

    // Start sending heartbeat messages at regular intervals
    startHeartbeat() {
        this.heartbeatInterval = setInterval(() => {
            this.send(this.heartbeatMessage);
        }, 60000); // Send heartbeat every 60 seconds
    }

    // Stop sending heartbeat messages
    stopHeartbeat() {
        if (this.heartbeatInterval) {
            clearInterval(this.heartbeatInterval);
            this.heartbeatInterval = null;
        }
    }

    // Handle tab visibility changes
    handleVisibilityChange() {
        if (document.visibilityState === "hidden") {
            this.disconnectTimeout = setTimeout(() => {
                this.disconnect();
            }, this.DISCONNECT_DELAY);
        } else if (document.visibilityState === "visible") {
            clearTimeout(this.disconnectTimeout); // Cancel disconnect if user returns
            if (this.waitingForActivation) {
                this.resumeReplacedConnection();
            } else {
                this.reconnect();
            }
        }
    }

    // Add a message listener to handle incoming WebSocket messages
    addMessageListener(callback) {
        this.callback = callback; // Store the callback for later use
        if (this.socket) {
            this.socket.onmessage = (event) => {
                callback(event.data);
            };
        }
    }

    // Remove the message listener
    removeMessageListener() {
        if (this.socket) {
            this.socket.onmessage = null;
        }
    }

    // Initialize the visibility change listener
    initVisibilityListener() {
        document.addEventListener(
            "visibilitychange",
            this.handleVisibilityChange
        );
        window.addEventListener("focus", this.resumeReplacedConnection);
    }

    // Clean up the visibility change listener
    cleanupVisibilityListener() {
        document.removeEventListener(
            "visibilitychange",
            this.handleVisibilityChange
        );
        window.removeEventListener("focus", this.resumeReplacedConnection);
    }

    // Clean up the socket and related resources
    cleanup() {
        this.disconnect();
        this.cleanupVisibilityListener();
        clearTimeout(this.disconnectTimeout);
        this.stopHeartbeat();
    }
}
