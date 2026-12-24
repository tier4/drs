#!/usr/bin/env python3

import os

import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, ExecuteProcess, GroupAction, OpaqueFunction,
                            RegisterEventHandler, TimerAction)
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import ComposableNodeContainer, LoadComposableNodes, PushRosNamespace
from launch_ros.descriptions import ComposableNode


def read_ros_parameter(param_file, name):
    """Read a parameter from a ROS 2 parameter file with a '/**' section."""
    with open(param_file) as f:
        data = yaml.safe_load(f)
    return data['/**']['ros__parameters'][name]


def launch_setup(context, *args, **kwargs):
    """Generate camera launch components with proper delay."""
    # Get launch configurations from context
    camera_id = LaunchConfiguration('camera_id').perform(context)
    param_root_dir = LaunchConfiguration('param_root_dir').perform(context)
    live_sensor = LaunchConfiguration('live_sensor').perform(context)
    set_readout_delay = LaunchConfiguration('set_readout_delay').perform(context)
    startup_delay = float(LaunchConfiguration('startup_delay').perform(context))
    use_v4l2_buffer_timestamps = LaunchConfiguration('use_v4l2_buffer_timestamps').perform(context)

    # Without live sensors (e.g. replaying a rosbag) no camera driver is started
    if live_sensor.lower() != 'true':
        return []

    # Create the root container name
    root_container_name = f'camera{camera_id}_container'
    camera_namespace = f'/sensing/camera/camera{camera_id}'

    # Create component container node
    component_container = ComposableNodeContainer(
        name=root_container_name,
        namespace='',
        package='rclcpp_components',
        executable='component_container',
        condition=IfCondition(LaunchConfiguration('live_sensor')),
        output='screen'
    )

    # Load v4l2_camera composable node
    v4l2_camera_node = ComposableNode(
        package='v4l2_camera',
        plugin='v4l2_camera::V4L2Camera',
        name='v4l2_camera',
        namespace=camera_namespace,
        remappings=[
            ('image_raw', 'image_raw'),
            ('image_raw/compressed', 'image_raw/compressed'),
            ('image_raw/compressedDepth', 'image_raw/compressedDepth'),
            ('image_raw/theora', 'image_raw/theora')
        ],
        parameters=[
            f'{param_root_dir}/camera{camera_id}/v4l2_camera.param.yaml',
            {
                'camera_frame_id': f'camera{camera_id}/camera_optical_link',
                'camera_info_url': f'file://{param_root_dir}/camera{camera_id}/camera_info.yaml',
                'use_sensor_data_qos': False,
                'publish_rate': -1.0,
                'use_image_transport': False,
                'use_v4l2_buffer_timestamps': use_v4l2_buffer_timestamps.lower() == 'true'
            }
        ],
        extra_arguments=[{'use_intra_process_comms': True}]
    )

    # Load v4l2_camera into the container
    load_v4l2_camera = LoadComposableNodes(
        composable_node_descriptions=[v4l2_camera_node],
        target_container=component_container,
        condition=IfCondition(LaunchConfiguration('live_sensor'))
    )

    # Load accelerated_image_processor composable node
    accelerated_image_processor_node = ComposableNode(
        package='accelerated_image_processor',
        plugin='gpu_imgproc::GpuImgProc',
        name='accelerated_img_proc',
        namespace=camera_namespace,
        remappings=[
            ('image_raw', 'image_raw'),
            ('camera_info', 'camera_info'),
            ('image_raw/compressed', 'image_raw/compressed')
        ],
        parameters=[
            f'{param_root_dir}/camera{camera_id}/accelerated_image_processor.param.yaml'
        ],
        extra_arguments=[{'use_intra_process_comms': True}]
    )

    # Load accelerated_image_processor into the container
    load_accelerated_image_processor = LoadComposableNodes(
        composable_node_descriptions=[accelerated_image_processor_node],
        target_container=component_container,
        condition=IfCondition(LaunchConfiguration('live_sensor'))
    )

    # Set the camera controls (trigger mode, readout delay, ...) before the stream starts.
    # tier4-camera-gmsl v3.x takes them as V4L2 controls and applies them at STREAMON,
    # so the camera nodes are loaded only after this has finished.
    v4l2_param_file = f'{param_root_dir}/camera{camera_id}/v4l2_camera.param.yaml'
    set_controls_cmd = [
        'python3',
        os.path.join(get_package_share_directory('drs_launch'), 'scripts', 'set_camera_controls.py'),
        '--video-device', read_ros_parameter(v4l2_param_file, 'video_device'),
    ]
    if set_readout_delay.lower() == 'true':
        delay_ms = read_ros_parameter(
            f'{param_root_dir}/camera{camera_id}/readout_delay.param.yaml', 'delay_ms')
        set_controls_cmd += ['--readout-delay-us', str(int(delay_ms) * 1000)]
    set_camera_controls = ExecuteProcess(
        cmd=set_controls_cmd,
        name=f'set_camera_controls_{camera_id}',
        output='screen',
        condition=IfCondition(LaunchConfiguration('live_sensor'))
    )
    load_camera_nodes = RegisterEventHandler(
        OnProcessExit(
            target_action=set_camera_controls,
            on_exit=[load_v4l2_camera, load_accelerated_image_processor]
        )
    )

    # Group all actions with explicit namespace
    camera_group = GroupAction([
        PushRosNamespace(camera_namespace),
        component_container,
        set_camera_controls,
        load_camera_nodes
    ])

    # If delay is specified, wrap in TimerAction
    if startup_delay > 0:
        return [TimerAction(
            period=startup_delay,
            actions=[camera_group]
        )]
    else:
        return [camera_group]


def generate_launch_description():
    # Declare launch arguments
    camera_id_arg = DeclareLaunchArgument(
        'camera_id',
        description='Camera ID number'
    )

    param_root_dir_arg = DeclareLaunchArgument(
        'param_root_dir',
        description='Root directory for parameter files'
    )

    live_sensor_arg = DeclareLaunchArgument(
        'live_sensor',
        description='Whether to boot sensor drivers for online mode'
    )

    set_readout_delay_arg = DeclareLaunchArgument(
        'set_readout_delay',
        default_value='true',
        description='Whether to set the readout delay in readout_delay.param.yaml (C2 cameras)'
    )

    startup_delay_arg = DeclareLaunchArgument(
        'startup_delay',
        default_value='0.0',
        description='Delay in seconds before starting the camera'
    )

    use_v4l2_buffer_timestamps_arg = DeclareLaunchArgument(
        'use_v4l2_buffer_timestamps',
        default_value='true',
        description='Use v4l2 buffer timestamps instead of ROS system time'
    )

    # Return the launch description
    return LaunchDescription([
        camera_id_arg,
        param_root_dir_arg,
        live_sensor_arg,
        set_readout_delay_arg,
        startup_delay_arg,
        use_v4l2_buffer_timestamps_arg,
        OpaqueFunction(function=launch_setup)
    ])
