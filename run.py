"""
Startup script
"""

import uvicorn
from backend.config import settings

if __name__ == "__main__":    
    import webbrowser
    webbrowser.open("http://localhost:8000")

    uvicorn.run(
        "backend.app:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=True,
        log_level="info",
    )
