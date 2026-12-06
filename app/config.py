import os
from dotenv import load_dotenv
load_dotenv()
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '')
GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-2.5-flash')
META_VERIFY_TOKEN = os.getenv('META_VERIFY_TOKEN', '')
META_ACCESS_TOKEN = os.getenv('META_ACCESS_TOKEN', '')
META_PHONE_NUMBER_ID = os.getenv('META_PHONE_NUMBER_ID', '')
META_APP_SECRET = os.getenv('META_APP_SECRET', '')
META_GRAPH_API_VERSION = os.getenv('META_GRAPH_API_VERSION', 'v23.0')
