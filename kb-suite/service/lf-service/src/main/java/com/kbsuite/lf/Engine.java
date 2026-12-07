/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.kbsuite.lf;

import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.net.URI;

/** Executes a task to completion, emitting its events; tests substitute a scripted engine. */
interface Engine {
    /**
     * Optional per-request model override from {@code runtimeConfig.modelConfig}.
     * Secrets stay in memory only and never appear in logs.
     */
    record ModelOverride(String provider, String baseUrl, String apiKey, String model,
            Double temperature, Double topP, Integer maxTokens) {
        void validate() {
            if (model == null || model.isBlank()) {
                throw new IllegalArgumentException("runtimeConfig.modelConfig.model is required");
            }
            if (baseUrl == null || baseUrl.isBlank()) {
                throw new IllegalArgumentException("runtimeConfig.modelConfig.baseUrl is required");
            }
            URI uri = URI.create(baseUrl.trim());
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (!("http".equals(scheme) || "https".equals(scheme))
                    || uri.getHost() == null || uri.getHost().isBlank()) {
                throw new IllegalArgumentException("runtimeConfig.modelConfig.baseUrl must be http(s)");
            }
            if (apiKey == null || apiKey.isBlank()) {
                throw new IllegalArgumentException("runtimeConfig.modelConfig.apiKey is required");
            }
            if (maxTokens != null && maxTokens <= 0) {
                throw new IllegalArgumentException("runtimeConfig.modelConfig.maxTokens must be positive");
            }
        }

        String resolvedProvider() {
            if (provider == null || provider.isBlank()) {
                return "OpenAI";
            }
            String normalized = provider.trim().toLowerCase(Locale.ROOT);
            if ("openai".equals(normalized) || "openai-compatible".equals(normalized)
                    || "openai_compatible".equals(normalized) || "dashscope".equals(normalized)) {
                return "OpenAI";
            }
            return provider.trim();
        }

        @Override
        public String toString() {
            return "ModelOverride[provider=" + provider + ", baseUrl=" + baseUrl
                    + ", apiKey=***, model=" + model + "]";
        }
    }

    /**
     * One run-stream request.
     *
     * @param input user text
     * @param kbIds knowledge bases in scope ({@code scope.kbIds})
     * @param mcpServers {@code runtimeConfig.mcpServers}
     * @param maxTurns per-request iteration cap, or null
     * @param history earlier exchanges of the conversation
     * @param modelConfig optional per-request model override ({@code runtimeConfig.modelConfig})
     */
    record RunRequest(String input, List<String> kbIds, List<Map<String, Object>> mcpServers,
            Integer maxTurns, List<TaskRegistry.Turn> history, ModelOverride modelConfig) {
        RunRequest(String input, List<String> kbIds, List<Map<String, Object>> mcpServers,
                Integer maxTurns, List<TaskRegistry.Turn> history) {
            this(input, kbIds, mcpServers, maxTurns, history, null);
        }
    }

    /**
     * Runs the task; must end with {@link LfTask#finish(String)}.
     *
     * @param task task to run
     * @param request what to run
     */
    void run(LfTask task, RunRequest request);
}
