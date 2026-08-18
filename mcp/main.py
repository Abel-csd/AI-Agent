"""
Startup script
"""

import uvicorn
from config import settings

if __name__ == "__main__":
    uvicorn.run(
        "app:app",  # 指向 mcp.app.py 里的 app
        host=settings.HOST,
        port=settings.PORT,
        reload=True,
        log_level="info",
    )
