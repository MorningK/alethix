import { Outlet } from 'react-router-dom';
import { TopNav } from './TopNav';

/** 全局布局：顶部导航 fixed，内容区用 pt-14 让位 */
export function AppLayout() {
  return (
    <div className="paper-shell bg-canvas min-h-full">
      <TopNav />
      <main className="pt-14">
        <div className="mx-auto box-border w-full max-w-[1440px] px-4 py-6 md:px-6 md:py-8">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
