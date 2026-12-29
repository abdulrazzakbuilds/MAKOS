/** Minimal structured logger used across the API services. */
export type Level = 'debug' | 'info' | 'warn' | 'error';

export class Logger {
  static log(level: Level, component: string, message: string) {
    process.stdout.write(JSON.stringify({ ts: Date.now(), level, component, message }) + '\n');
  }
  static info(component: string, message: string) { Logger.log('info', component, message); }
  static warn(component: string, message: string) { Logger.log('warn', component, message); }
}
