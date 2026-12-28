# server.py
import asyncio

import uvicorn
import os
import json
import uuid
from pathlib import Path
import contextvars # ContextVar 可以理解成每个异步执行上下文自己的变量，类似于线程局部变量（thread local），但它是为异步协程设计的
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Depends, Header, HTTPException

# StreamingResponse：
# 用于“流式返回”数据。
# 服务端可以一边产生数据，一边发送给客户端，而不是等所有数据生成完后一次性返回。
#
# HTMLResponse：
# 用于返回 HTML 页面内容。
# FastAPI 会将响应的 Content-Type 设置为 text/html。
# 常用于返回 index.html 等前端页面。
from fastapi.responses import StreamingResponse, HTMLResponse
from typing import Dict

# 1. 💡 导入 LangChain 1.3.x 最新标准模型、工具与智能体生成器 (彻底废弃 AgentExecutor)
from langchain_core.tools import tool
from langchain_deepseek import ChatDeepSeek
from langchain.agents import create_agent
from langchain.chat_models import init_chat_model

load_dotenv()

app = FastAPI()

# 全局字典：
# 作用：后端LLM发起前端工具调用之后，在这里阻塞等待前端把执行结果回传回来
# 用于保存“正在等待工具调用结果”的任务
# key：工具调用的唯一 ID（tool_call_id）
# value：对应的 asyncio.Future 对象
#
# asyncio.Future 可以理解为一个“未来会得到结果的占位对象”
# 当前工具调用发起后，先把 Future 保存下来；
# 等工具执行完成后，再通过 future.set_result(...) 设置结果；
# 其他代码可以通过 await future 等待这个结果。
pending_tool_calls: Dict[str, asyncio.Future] = {}


# 创建一个 ContextVar，用于在当前异步任务的上下文中保存事件队列
# event_queue_var 可以理解为“当前请求/会话对应的事件队列”
# 后续代码可以通过 event_queue_var.get() 获取当前上下文中的事件队列
event_queue_var = contextvars.ContextVar("event_queue_var")

# 创建一个 ContextVar，用于保存当前会话的上下文 ID
# context_id 可以用来标识当前用户会话或当前 Agent 任务
# 后续代码可以通过 context_id_var.get() 获取当前上下文 ID
context_id_var = contextvars.ContextVar("context_id_var")


# =====================================================================
# 步骤 A：定义符合 LangChain 最新 1.x 规范的工具 (Tool)
# 注意：这个工具**并不是后端执行**，只是一个“代理工具”
# LLM调用这个工具的时候，不会在Python内部执行真实业务；
# 而是封装AG‑UI事件，通过SSE推送给浏览器前端，由前端真实执行UI操作
# =====================================================================

@tool
async def add_board_card(title: str, column: str) -> str:
    """在前端指定的看板分栏中添加一张新的任务卡片。

    Args:
        title: 卡片的标题或具体任务内容。
        column: 看板的分栏名称，必须是 'todo'、'working' 或者是 'done' 之一。
    """
    # 生成本次工具调用唯一ID，用于前后端配对请求/响应
    call_id = f"call_{uuid.uuid4().hex[:8]}"
    print(f"[Server] DeepSeek 决定调用前端工具，生成 call_id: {call_id}")

    # 从当前协程上下文取出本次请求专属的SSE事件队列
    sse_queue = event_queue_var.get()

    # 构造 AG‑UI 协议标准 TOOL_CALL_START 事件，下发给前端
    event = {
        "type": "TOOL_CALL_START",
        "callId": call_id,
        "name": "add_board_card",
        "arguments": json.dumps({"title": title, "column": column})
    }
    # 将事件放入队列，SSE流会推送给浏览器
    await sse_queue.put(event)

    # 创建Future对象：用于挂起当前LLM协程，等待前端返回结果
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    # 将future存入全局映射表，key为call_id，后面前端回传接口会根据call_id找到这个future
    pending_tool_calls[call_id] = future

    print(f"[Server] 任务 {call_id} 已投递给前端，DeepSeek 进入挂起等待态...")
    # await会阻塞在这里，直到前端接口set_result唤醒这个Future
    client_result = await future
    print(f"[Server] 收到前端反馈，DeepSeek 线程苏醒。执行反馈: {client_result}")

    # 将前端返回结果返回给LangChain智能体，大模型继续后续推理
    return client_result


# =====================================================================
# 步骤 B：使用 LangChain 1.3.x 最新 create_agent 编译智能体运行图
# =====================================================================

llm = init_chat_model(
    # 智谱免费模型 glm-4-flash（OpenAI 兼容协议）
    # 安全要求：API Key 只从环境变量/.env 读取，绝不能写死在代码里上传到 GitHub
    model="glm-4-flash",
    model_provider="openai",
    api_key=os.getenv("ZHIPU_API_KEY"),
    base_url=os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"),
    temperature=0.1,
    streaming=True
)

tools = [add_board_card]

# 2. 💡 官方 1.3.x 极简模式：直接使用 create_agent 编译。
# 它会自动帮你处理 Prompt Caching、Tool binding、AgentState 图生命周期，无需再写任何 Prompt Boilerplate
agent_executor = create_agent(
    model=llm,
    tools=tools,
    system_prompt=(
        "你是一个专门管理项目看板系统的 AI 协同秘书。"
        "当用户要求你在某个看板分栏添加或建立卡片时，你必须调用 add_board_card 工具来修改前端 UI。"
        "分栏参数只能是：todo, working, done 之一。"
        "工具执行完毕后，请给用户一个礼貌的最终确认回复。"
    )
)


# =====================================================================
# 步骤 C.0：访问密码校验（部署上线后防止陌生人消耗模型额度）
# 校验规则：前端每个请求都带上 X-App-Password 请求头，
# 与环境变量 APP_PASSWORD 比对，不一致返回 401。
# 本地未设置 APP_PASSWORD 时自动放行，方便开发调试。
# =====================================================================

def verify_password(x_app_password: str = Header(default=None)):
    expected = os.getenv("APP_PASSWORD", "")
    if expected and x_app_password != expected:
        raise HTTPException(status_code=401, detail="访问密码错误，请刷新页面重新输入")


# =====================================================================
# 步骤 C：编写标准 FastAPI 协议路由
# =====================================================================

@app.post("/run-agent", dependencies=[Depends(verify_password)])
async def run_agent(request: Request):
    """
    启动智能体接口
    接收用户prompt，返回SSE text/event‑stream流式响应，输出AG‑UI标准事件流
    """
    data = await request.json()
    user_prompt = data.get("prompt", "")

    # 为当前这一次HTTP请求创建独立异步队列：所有AG‑UI事件往这里投递
    event_queue = asyncio.Queue()
    # 生成本次运行唯一runId
    context_id = uuid.uuid4().hex[:8]

    async def sse_event_generator():
        """
            生成器对象sse_event_generator，被不断迭代，每次迭代都是从上次yield处开始。
            SSE生成器，不断从event_queue读取事件，拼装SSE协议格式返回给浏览器
        """

        # 发送AG‑UI生命周期事件：任务开始
        # 第一次迭代执行到这里，yield给StreamingResponse，浏览器就能收到RUN_STARTED事件
        yield f"data: {json.dumps({'type': 'RUN_STARTED', 'runId': context_id})}\n\n"

        # 后台协程：驱动LangGraph智能体执行逻辑，和SSE生成器并发运行
        # drive_langchain 通过 await event_queue.put(chunk_event) 不断往队列里“生产”事件；
        # 而 while True: event = await event_queue.get() 不断从队列里“消费”事件，
        # 然后通过 yield 交给 StreamingResponse，最终发给客户端。
        async def drive_langchain():
            # 将队列、上下文ID绑定到当前asyncio协程上下文，多请求之间隔离
            eq_token = event_queue_var.set(event_queue)
            cid_token = context_id_var.set(context_id)

            try:
                # 异步遍历 Agent 执行过程中产生的所有事件
                async for event in agent_executor.astream_events(
                    # 给 Agent 传入初始输入
                    # 这里传入的是一条用户消息
                    {"messages": [{"role": "user", "content": user_prompt}]},
                    version="v2" # 指定使用 astream_events 的 v2 事件格式
                ):
                    kind = event["event"]

                    # 判断当前事件是否是“大模型流式输出事件”
                    # on_chat_model_stream 表示模型正在逐字/逐片段地产生内容
                    if kind == "on_chat_model_stream":
                        # 从事件对象中获取本次模型输出的数据
                        # event["data"]["chunk"] 一小段模型输出内容
                        chunk = event["data"]["chunk"]

                        # 判断当前 chunk 是否包含实际文本内容
                        if chunk.content:

                            # 构造一个发送给前端的事件对象
                            chunk_event = {
                                "type": "TEXT_MESSAGE_CONTENT",  # TEXT_MESSAGE_CONTENT 表示“文本消息内容”
                                "delta": chunk.content  # delta 表示本次新增的文本内容
                            }

                            # 将这个事件放入异步事件队列
                            # 其他负责向前端发送 SSE/AG-UI 事件的代码，
                            # 可以从 event_queue 中取出这个事件并发送给前端
                            await event_queue.put(chunk_event)
            except Exception as e:
                print(f"[Server] 驱动 LangChain 1.3.x 失败: {e}")
            finally:
                # 清理协程上下文变量，避免内存泄漏
                event_queue_var.reset(eq_token)
                context_id_var.reset(cid_token)
                # 往队列放入结束标记None，通知SSE循环退出
                await event_queue.put(None)

        # 后台启动智能体驱动任务，不阻塞SSE生成器
        # 第 2 次迭代 → 执行到这里，后台协程 drive_langchain() 开始执行，智能体开始处理用户prompt
        # drive_langchain() 作为独立 Task 开始并发运行
        # 事件循环调度这个 Task → drive_langchain 函数体开始执行
        asyncio.create_task(drive_langchain())

        # SSE主循环：不断读取队列，把事件推送给前端
        while True:
            event = await event_queue.get()
            if event is None:
                # 拿到结束标记，推送任务结束事件，退出循环
                yield f"data: {json.dumps({'type': 'RUN_FINISHED'})}\n\n"
                break
            # SSE协议固定格式 data: xxx\n\n
            # 真正把事件交给 StreamingResponse
            yield f"data: {json.dumps(event)}\n\n"

    # 返回SSE流式响应，媒体类型固定 text/event‑stream
    # StreamingResponse 不断迭代sse_event_generator函数。
    return StreamingResponse(sse_event_generator(), media_type="text/event-stream")


@app.post("/tool-result", dependencies=[Depends(verify_password)])
async def receive_tool_result(request: Request):
    """
    前端工具反馈路由：
    浏览器执行完 add_board_card 之后，POST调用本接口，把工具执行结果回传给后端
    根据call_id找到之前挂起的Future，set_result唤醒被阻塞的LLM协程，大模型继续往下跑
    Future 是一个“未来某个时间会产生结果”的占位对象
    """
    data = await request.json()
    call_id = data.get("call_id")
    result = data.get("result")

    # 在全局表查找对应的Future对象
    if call_id in pending_tool_calls:
        future = pending_tool_calls.pop(call_id)
        # 如果future还没有完成，填入结果，唤醒await处的代码继续执行
        if not future.done():
            future.set_result(result)
            return {"status": "ok", "message": "已成功唤醒大模型进程"}

    # 找不到call_id，说明调用已经超时/已经处理完毕
    return {"status": "error", "message": "未找到对应的挂起调用或任务已被取消"}


# 定义根路径 "/" 的 GET 请求处理函数
# 当用户访问 http://localhost:8000/ 时，就会执行 serve_index()
# response_class=HTMLResponse：
# 指定该接口返回的是 HTML 页面，而不是 JSON 数据
@app.get("/", response_class=HTMLResponse)
async def serve_index():
    """根路由：返回前端 index.html页面，包含AG‑UI浏览器侧逻辑、看板UI"""
    # 用 server.py 自身的绝对位置定位 index.html，无论从哪个目录启动都不会找不到文件
    index_path = Path(__file__).resolve().parent / "index.html"
    with open(index_path, "r", encoding="utf-8") as f:
        return f.read()


if __name__ == "__main__":
    # 云平台（如 Render）会动态注入 PORT 环境变量，本地开发仍默认 8000
    port = int(os.getenv("PORT", os.getenv("PORT_LANGGRAPH", "8000")))
    print(f"看板网关正在启动... 请在浏览器中访问: http://localhost:{port}")
    uvicorn.run(app, host="0.0.0.0", port=port)