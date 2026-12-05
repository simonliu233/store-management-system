"""Assets and templates for the shared camera and replay view."""
from flask import Blueprint

camera_web = Blueprint("vision", __name__, static_folder="static", template_folder="templates",
                       static_url_path="/vision-assets")
