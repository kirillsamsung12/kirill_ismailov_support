import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://localhost:18080';
const MODE = __ENV.MODE || 'mixed';
const RATE = Number(__ENV.RATE || 10);
const DURATION = __ENV.DURATION || '30s';
const MAX_TICKET_ID = Number(__ENV.MAX_TICKET_ID || 3000);

export const options = {
  scenarios: {
    load_step: {
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: DURATION,
      preAllocatedVUs: 30,
      maxVUs: 120,
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<500'],
    http_req_failed: ['rate<0.01'],
  },
};

// Отказы по бизнес-правилам варианта (409 при повторном закрытии или комментарии в закрытую заявку)
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 299 }, 409));

export function setup() {
  const res = http.post(
    `${BASE_URL}/api/login`,
    JSON.stringify({ login: 'support_lead', password: 'changeme' }),
    { headers: { 'Content-Type': 'application/json' } }
  );
  check(res, { 'login 200': (r) => r.status === 200 });
  return { cookie: res.cookies.support_session[0].value };
}

export default function (data) {
  const params = {
    cookies: { support_session: data.cookie },
    headers: { 'Content-Type': 'application/json' },
  };

  if (MODE === 'heavy') {
    const res = http.get(`${BASE_URL}/api/summary`, params);
    check(res, { 'summary 200': (r) => r.status === 200 });
    return;
  }

  // Смешанный профиль по весам (сумма весов = 100)
  const roll = Math.random() * 100;
  if (roll < 35) {
    http.get(`${BASE_URL}/api/tickets?page=1&size=25`, params);
  } else if (roll < 55) {
    http.get(`${BASE_URL}/api/tickets?category_id=3&status=in_progress`, params);
  } else if (roll < 80) {
    const id = 1 + Math.floor(Math.random() * MAX_TICKET_ID);
    http.get(`${BASE_URL}/api/tickets/${id}`, params);
  } else if (roll < 88) {
    http.post(
      `${BASE_URL}/api/tickets`,
      JSON.stringify({ category_id: 2, title: 'Запрос доступа к БД', body: 'Прошу выдать роль чтения' }),
      params
    );
  } else if (roll < 95) {
    const id = 1 + Math.floor(Math.random() * 1000);
    http.post(
      `${BASE_URL}/api/tickets/${id}/comments`,
      JSON.stringify({ body: 'Принято в работу дежурным инженером' }),
      params
    );
  } else if (roll < 98) {
    const id = 1 + Math.floor(Math.random() * 1000);
    http.patch(
      `${BASE_URL}/api/tickets/${id}/status`,
      JSON.stringify({ status: 'in_progress' }),
      params
    );
  } else {
    http.get(`${BASE_URL}/api/summary`, params);
  }
}
