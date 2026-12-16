const domains = [
    { name: '구매 (Procurement) · 송승현', url: '/docs/procurement' },
    { name: '사용자·인증 (User/Auth) · 백상준', url: '/docs/auth' },
    { name: '부품 (Item) · 송승준', url: '/docs/item' },
    { name: '재고 (Inventory) · 차원우', url: '/docs/inventory' },
    { name: '판매 (Sales) · 송승현', url: '/docs/sales' },
    { name: '알림 (Notification) · 송승준', url: '/docs/notification' }
  ];

SwaggerUIBundle({
  dom_id: '#swagger-ui',
  urls: domains,
  presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
  responseInterceptor(response) {
    if (new URL(response.url, window.location.href).pathname.startsWith('/docs/') && response.ok) {
      const spec = JSON.parse(response.text);
      const domain = domains.find(entry => entry.url === new URL(response.url, window.location.href).pathname);
      if (domain && spec.info) {
        if (spec.info.title === 'OpenAPI definition') {
          spec.info.title = domain.name.split(' (')[0] + ' API';
        }
        if (!spec.info.description && Object.keys(spec.paths || {}).length === 0) {
          spec.info.description = '현재 배포된 버전에 등록된 API가 없습니다.';
        }
      }
      if (domain?.url === '/docs/procurement') {
        for (const [path, summary] of Object.entries({
          '/api/vendors': '공급사 목록',
          '/api/vendors/{code}': '공급사 상세'
        })) {
          const operation = spec.paths?.[path]?.get;
          if (operation) operation.summary ||= summary;
        }
      }
      const protectedPath = {
        '/docs/procurement': /^\/api\/(?:v1\/)?(vendors|purchase-orders)(\/|$)/,
        '/docs/sales': /^\/api\/(?:v1\/)?sales-orders(\/|$)/,
        '/docs/inventory': /^\/api\/inventory(\/|$)/
      }[domain?.url];
      if (protectedPath) {
        for (const [path, operations] of Object.entries(spec.paths || {})) {
          if (!protectedPath.test(path)) continue;
          for (const method of ['get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'trace']) {
            const operation = operations[method];
            if (!operation) continue;
            spec.components ||= {};
            spec.components.securitySchemes ||= {};
            spec.components.securitySchemes.bearerAuth ||= { type: 'http', scheme: 'bearer', bearerFormat: 'JWT' };
            const requirements = operation.security ?? spec.security ?? [];
            operation.security = requirements.length
              ? requirements.map(requirement => ({ ...requirement, bearerAuth: [] }))
              : [{ bearerAuth: [] }];
          }
        }
      }
      spec.servers = [{ url: window.location.origin }];
      response.text = JSON.stringify(spec);
      response.data = response.text;
    }
    return response;
  },
  onComplete() {
    const label = document.querySelector('.select-label > span');
    if (label) label.textContent = '서비스';
  },
  defaultModelsExpandDepth: 0,
  deepLinking: true,
  layout: 'StandaloneLayout',
  validatorUrl: null
});
