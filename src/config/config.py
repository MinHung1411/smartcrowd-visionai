import os
from datetime import timedelta
from dotenv import load_dotenv

# Load .env file trước khi đọc biến môi trường
load_dotenv()

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'your-secret-key-here-change-in-production'
    # Database connection: Databricks Unity Catalog or SQLite fallback for local dev
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL')
    if not SQLALCHEMY_DATABASE_URI:
        basedir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{os.path.join(basedir, 'smartcrowd.db')}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    
    # Engine options based on dialect
    if SQLALCHEMY_DATABASE_URI.startswith('databricks'):
        SQLALCHEMY_ENGINE_OPTIONS = {
            'pool_pre_ping': True,
            'pool_recycle': 3600,
            'connect_args': {
                '_socket_timeout': 60,
            }
        }
    else:
        SQLALCHEMY_ENGINE_OPTIONS = {
            'pool_pre_ping': True,
        }
    
    # Upload settings
    UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'uploads')
    MAX_CONTENT_LENGTH = 100 * 1024 * 1024  # 100MB max file size for CCTV clips
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'jfif', 'avif', 'tiff', 'tif', 'heic', 'heif', 'mp4', 'avi', 'mov', 'mkv', 'webm', 'wmv'}
    
    # Session settings (Cross-site & Iframe support for Hugging Face Spaces)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=24)
    SESSION_COOKIE_SECURE = True
    SESSION_COOKIE_SAMESITE = 'None'
    SESSION_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = True
    REMEMBER_COOKIE_SAMESITE = 'None'
    REMEMBER_COOKIE_HTTPONLY = True
    
    # YOLO model settings (YOLOv11 CrowdHuman)
    YOLO_MODEL_PATH = os.environ.get('YOLO_MODEL_PATH') or 'best.pt'
    
    # Crowd Monitoring Settings
    CROWD_ALERT_THRESHOLD = int(os.environ.get('CROWD_ALERT_THRESHOLD', 20))
    LINE_POSITION_PERCENT = float(os.environ.get('LINE_POSITION_PERCENT', 0.5))
