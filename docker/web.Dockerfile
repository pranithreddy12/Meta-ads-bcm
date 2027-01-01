FROM node:22-slim
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci
COPY apps/web .
# Written into the pages when they are built. None of them is secret.
ARG NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY LEGAL_NAME CONTACT_EMAIL
RUN NEXT_TELEMETRY_DISABLED=1 npm run build && chown -R node .next
USER node
ENV NODE_ENV=production
CMD ["npm", "start"]
