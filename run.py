import sys
import signal
from config import config
from database import init_db
from scheduler import start_scheduler, stop_scheduler
from web.app import app

def handle_sigint(sig, frame):
    print("\nShutting down Etsy Hunter AI gracefully...")
    stop_scheduler()
    sys.exit(0)

if __name__ == "__main__":
    signal.signal(signal.SIGINT, handle_sigint)
    
    print("=" * 60)
    print(" 🚀 ETSY HUNTER AI • US DOMESTIC MARKET ENGINE")
    print(f" Target Market: {config.TARGET_MARKET} (Currency: {config.CURRENCY})")
    print(" Trend scan: disabled until a verified source is configured")
    print(f" Dashboard URL: http://localhost:{config.PORT}")
    print("=" * 60)

    # Initialize Database Schema
    init_db()

    # Start 3-Hour Automation Scheduler
    start_scheduler()

    # Launch Web Control Panel
    try:
        app.run(host="127.0.0.1", port=config.PORT, debug=False, use_reloader=False)
    except (KeyboardInterrupt, SystemExit):
        stop_scheduler()
