# Lambda container image. The agent starts the MCP server as a subprocess over stdio,
# so both live in the same image.
FROM public.ecr.aws/lambda/python:3.12

COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt

COPY tradechat ${LAMBDA_TASK_ROOT}/tradechat
COPY mcp_server ${LAMBDA_TASK_ROOT}/mcp_server
COPY api ${LAMBDA_TASK_ROOT}/api

ENV PYTHONPATH=${LAMBDA_TASK_ROOT}
CMD ["api.app.handler"]
