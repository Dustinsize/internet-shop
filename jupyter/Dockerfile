FROM quay.io/jupyter/base-notebook:python-3.13

COPY requirements.txt /tmp/requirements-jupyter.txt
RUN pip install --no-cache-dir -r /tmp/requirements-jupyter.txt

# Токен берётся из переменной окружения JUPYTER_TOKEN; рабочая папка — смонтированные ноутбуки
CMD ["start-notebook.py", "--ServerApp.root_dir=/home/jovyan/work"]
