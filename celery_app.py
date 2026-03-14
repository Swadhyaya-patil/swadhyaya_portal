from app import create_app
from tasks.celery_tasks import make_celery, register_tasks

flask_app = create_app('production')
celery = make_celery(flask_app)
register_tasks(celery)
