# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under the License
# is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express
# or implied. See the License for the specific language governing permissions and limitations under
# the License.
#
# Copied from openJiuwen DataSwarm (jiuwenswarm/channels/web/dataagent/connectors/errors.py).
# Modified for kb-suite onto-data: only the error classes onto-data raises are kept.
"""连接器对外暴露的稳定错误类型。"""


class ConnectorError(Exception):
    code = "connector_error"
    retryable = False


class QueryValidationError(ConnectorError):
    code = "query_validation_failed"
