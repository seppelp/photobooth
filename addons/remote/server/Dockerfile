FROM node:24-slim
WORKDIR /app
COPY package.json ./
COPY src ./src
COPY web ./web
RUN chown -R node:node /app
USER node
ENV PORT=8098 HOST=0.0.0.0 WEB_DIR=/app/web DATA_DIR=/data NODE_ENV=production
EXPOSE 8098
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD node -e "fetch('http://127.0.0.1:8098/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["node", "src/server.ts"]
