// Adapted on 2026-11-30 from Seanime v3.10.5 MainSidebar, SidebarNavigation,
// SidebarFooter and SidebarUser (GPL-3.0).
import { AppSidebar, useAppSidebarContext } from "@/components/ui/app-layout"
import { DropdownMenu, DropdownMenuItem, DropdownMenuSub } from "@/components/ui/dropdown-menu"
import { VerticalMenu, type VerticalMenuItem } from "@/components/ui/vertical-menu"
import { useTheme } from "next-themes"
import React from "react"
import { BiUserCircle } from "react-icons/bi"
import { FiSearch } from "react-icons/fi"
import { IoHomeOutline } from "react-icons/io5"
import { LuCalendar, LuCompass, LuDownload, LuLibrary, LuListTodo, LuRss, LuSettings } from "react-icons/lu"
import { TbReportSearch } from "react-icons/tb"
import { BangumiAccountDialog, useBangumiAccount } from "../collection/collections"

type User = { id: number; username: string; is_admin: boolean }

export type MainSidebarProps = {
    path: string
    user: User | null
    onNavigate: (to: string) => void
    onLogout?: () => Promise<void>
}

export function MainSidebar({ path, user, onNavigate, onLogout }: MainSidebarProps) {
    const ctx = useAppSidebarContext()
    const { theme, setTheme } = useTheme()
    const [accountOpen, setAccountOpen] = React.useState(false)
    const [bindingOpen, setBindingOpen] = React.useState(false)
    const bangumi = useBangumiAccount(user?.id)
    const [logoutError, setLogoutError] = React.useState("")
    const collapsed = !ctx.isBelowBreakpoint

    const item = (id: string, name: string, href: string, iconType: React.ElementType, guarded = false, tooltipName?: string): VerticalMenuItem | null => {
        if (guarded && !user) return null
        return {
            id,
            name,
            href,
            iconType,
            tooltipName,
            isCurrent: path === href || (href === "/home" && path === "/"),
        }
    }

    const primaryItems = [
        item("home", "首页", "/home", IoHomeOutline),
        item("calendar", "日历", "/calendar", LuCalendar),
        item("collections", "我的收藏", "/collections", LuListTodo, true),
        item("discover", "发现", "/discover", LuCompass),
        item("search", "搜索", "/search", FiSearch),
        item("library", "媒体库", "/library", LuLibrary, true),
        item("tasks", "任务", "/requests", TbReportSearch, true),
        item("following", "追番", "/following", LuRss, true, "追番与 RSS"),
        item("auto-downloader", "自动下载", "/auto-downloader", LuDownload, true),
    ].filter((value): value is VerticalMenuItem => value !== null)
        .filter(value => !ctx.isBelowBreakpoint || !["home", "search", "calendar", "collections"].includes(value.id || ""))

    const footerItems = [
        item("settings", "设置", "/settings", LuSettings, true),
    ].filter((value): value is VerticalMenuItem => value !== null)

    async function logout() {
        if (!onLogout) return
        setLogoutError("")
        try {
            await onLogout()
        } catch (error) {
            setLogoutError(error instanceof Error ? error.message : "退出失败")
        }
    }

    function navigate(to: string) {
        setAccountOpen(false)
        if (ctx.isBelowBreakpoint) ctx.setOpen(false)
        onNavigate(to)
    }

    function handleLink(event: React.MouseEvent<HTMLElement>) {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
        const href = (event.currentTarget as HTMLAnchorElement).getAttribute("href")
        if (href && href.startsWith("/")) {
            event.preventDefault()
            navigate(href)
        }
    }

    return (
        <AppSidebar
            aria-label="侧边栏"
            mobileDrawerProps={{
                title: "导航",
                contentClass: "!w-[calc(100%-3rem)] !max-w-[20rem] flex flex-col",
                closeClass: "!right-3 !top-3 !size-11",
            }}
            className="group/main-sidebar h-full flex flex-col justify-between w-full overflow-x-hidden overflow-y-auto lg:bg-transparent [&::-webkit-scrollbar]:hidden [scrollbar-width:none]"
        >
            <div>
                <div className="mb-4 p-4 pb-0 flex justify-center w-full mt-2">
                    <button
                        type="button"
                        aria-label="Anime115 首页"
                        title="Anime115"
                        className="size-11 lg:size-10 rounded-[--radius-md] border border-brand-400/20 bg-brand-800 text-white text-3xl font-black leading-none transition hover:bg-brand-700"
                        onClick={() => navigate("/home")}
                    >
                        A
                    </button>
                </div>
                <VerticalMenu
                    className="px-4"
                    collapsed={collapsed}
                    itemClass="relative"
                    itemContentClass="h-11 lg:h-10"
                    itemChevronClass="hidden"
                    items={primaryItems}
                    isSidebar
                    onLinkItemClick={handleLink}
                    onAnyItemClick={() => { if (ctx.isBelowBreakpoint) ctx.setOpen(false) }}
                />
            </div>

            <div className="mt-auto flex w-full gap-2 flex-col px-4 shrink-0 pb-2">
                <VerticalMenu
                    collapsed={collapsed}
                    itemClass="relative"
                    itemContentClass="h-11 lg:h-10"
                    itemChevronClass="hidden"
                    items={footerItems}
                    isSidebar
                    onLinkItemClick={handleLink}
                    onAnyItemClick={() => { if (ctx.isBelowBreakpoint) ctx.setOpen(false) }}
                />
                <DropdownMenu
                    open={accountOpen}
                    onOpenChange={setAccountOpen}
                    side="right"
                    align="end"
                    trigger={<button type="button" className="w-full flex p-2 pt-1 items-center space-x-3" aria-label={user ? "账号菜单" : "登录和外观"} title={collapsed ? (user ? "账号菜单" : "登录和外观") : undefined}>
                        {bangumi.data?.avatar ? <img alt="" width="32" height="32" src={bangumi.data.avatar} className="size-8 shrink-0 rounded-full" /> : <BiUserCircle aria-hidden="true" className="size-8 shrink-0 text-[--muted] transition hover:text-[--foreground]" />}
                        {!collapsed && <span className="truncate text-sm text-[--muted]">{user?.username || "登录"}</span>}
                    </button>}
                >
                    <DropdownMenuSub triggerContent="外观">
                        {(["system", "light", "dark"] as const).map(value => <DropdownMenuItem key={value} onSelect={() => setTheme(value)}>
                            {value === "system" ? "跟随系统" : value === "light" ? "浅色" : "深色"}{theme === value ? " ✓" : ""}
                        </DropdownMenuItem>)}
                    </DropdownMenuSub>
                    {user?.is_admin && <DropdownMenuItem onSelect={() => navigate("/admin")}>账号管理</DropdownMenuItem>}
                    {user && <DropdownMenuItem onSelect={() => {setAccountOpen(false);if(ctx.isBelowBreakpoint)ctx.setOpen(false);setBindingOpen(true)}}>Bangumi 账号</DropdownMenuItem>}
                    {user ? <DropdownMenuItem onSelect={() => { void logout() }}>退出</DropdownMenuItem>
                        : <DropdownMenuItem onSelect={() => navigate("/login")}>登录</DropdownMenuItem>}
                </DropdownMenu>
                {logoutError && <div role="alert" className="px-3 py-2 text-xs text-red-300">{logoutError}</div>}
            </div>
            {bindingOpen && user && <BangumiAccountDialog user={user} close={()=>setBindingOpen(false)} />}
        </AppSidebar>
    )
}
