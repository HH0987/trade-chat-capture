# One image, three entry points (set by infra/template.yaml):
#   api.app.handler               HTTP API
#   api.worker_lambda.handler     SQS worker that runs extraction jobs
#   api.migrate_lambda.handler    database migrations, invoked once per deploy
# The agents start the MCP servers as subprocesses over stdio, so they ship in the same image.
FROM public.ecr.aws/lambda/python:3.12

COPY requirements.lock ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.lock

COPY tradechat ${LAMBDA_TASK_ROOT}/tradechat
COPY mcp_server ${LAMBDA_TASK_ROOT}/mcp_server
COPY api ${LAMBDA_TASK_ROOT}/api
COPY migrations ${LAMBDA_TASK_ROOT}/migrations
COPY alembic.ini ${LAMBDA_TASK_ROOT}/

ENV PYTHONPATH=${LAMBDA_TASK_ROOT} \
    TRADECHAT_ENV=prod \
    TRADECHAT_LOG_FORMAT=json \
    TRADECHAT_JOB_MODE=sqs
CMD ["api.app.handler"]
